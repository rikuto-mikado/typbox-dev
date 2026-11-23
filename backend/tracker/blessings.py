"""
BLESSINGS: permanent passives, each bound to one study category.

A blessing opens by itself once enough hours have been logged in all
(`hours`); nothing is bought. An open blessing is BOUND to one of the user's
in-progress categories and works only on that category's logs:
- a category holds at most one blessing, and a blessing sits on at most one
  category, so one "best" blessing can't be stacked on every subject;
- binding and unbinding are free, but a blessing taken off a category rests
  COOLDOWN_HOURS before it can be bound again, so it can't be swapped log by
  log;
- a category deleted or marked DONE lets its blessing go on its own, with no
  rest (prune).
The bindings live on the profile: blessing_bindings {blessing_id: category_id}
and blessing_cooldowns {blessing_id: ISO moment it may be bound again}.

What a blessing adds is worked out once, when the log is committed, and kept
on the log (`blessing_bits`, with the blessing in `blessing`), so rebinding
never rewrites the past and a log made under a blessing that has since left
the list keeps what it earned. Editing a log's minutes works its bonus out
again under the blessing it was committed with. The ledger
(economy.bits_summary) adds sum(blessing_bits).

Two blessings act on BOSS RAIDs rather than (only) on BITS: the log keeps the
blessing it was committed under and challenges.py reads it (CHRONO SYNC's
earlier critical hit, VANGUARD's harder, counter-free hit).
"""

import math
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Category, StudyLog, UserProfile
from .timezones import user_week_start, week_start_date

# What a log earns at the base rate (economy.BITS_PER_HOUR; kept here so the
# two modules don't import each other).
BITS_PER_HOUR = 100
# No single log earns more than this from a share-of-BITS blessing.
MAX_BONUS = 300
# Hours a blessing rests after it is taken off a category.
COOLDOWN_HOURS = 24
# TARGET LOCK's flat award (the most any blessing pays on one log).
TARGET_BONUS = 250

# CHRONO SYNC: a TIMER log hits a raid boss critically from this long.
CHRONO_CRIT_MINUTES = 60
# VANGUARD: how much harder its logs hit a raid boss.
VANGUARD_POWER = 1.25

# id: name, tagline (the effect in a line), detail, the hours logged in all
# that open it, and the rule (see _bonus).
BLESSINGS = {
    "monolith": {
        "name": "MONOLITH",
        "tagline": "+12% on 90-min logs, +18% from 3 hours",
        "detail": "For long sittings: logs of 90 minutes or more in its category earn +12% BITS, and +18% from 180 minutes.",
        "hours": 10,
        "rule": ("long", ((180, 18), (90, 12))),
    },
    "metronome": {
        "name": "METRONOME",
        "tagline": "+15% on 15-40 min logs, minutes round up",
        "detail": "Logs of 15 to 40 minutes in its category earn +15% BITS and count as if they ran to the next 5 minutes. The day's first three such logs only.",
        "hours": 25,
        "rule": ("short", 15, 15, 40, 3, 5),
    },
    "target_lock": {
        "name": "TARGET LOCK",
        "tagline": "+250 BITS for hitting the weekly target",
        "detail": "The log that brings its category up to its weekly target hours earns +250 BITS, once per calendar week.",
        "hours": 50,
        "rule": ("target", TARGET_BONUS),
    },
    "chrono_sync": {
        "name": "CHRONO SYNC",
        "tagline": "+10% on TIMER logs; raid crits from 60 min",
        "detail": "Logs in its category committed from the TIMER (stopwatch) earn +10% BITS, and land a BOSS RAID critical hit from 60 minutes instead of 90.",
        "hours": 100,
        "rule": ("timer", 10),
    },
    "first_light": {
        "name": "FIRST LIGHT",
        "tagline": "+20% on the day's first log",
        "detail": "When the day's first log is in its category and runs 30 minutes or more, it earns +20% BITS.",
        "hours": 150,
        "rule": ("first_of_day", 20, 30),
    },
    "resonance": {
        "name": "RESONANCE",
        "tagline": "+20% of what a buff paid on the log",
        "detail": "When a shop BUFF pays on a log in its category, the log earns another 20% of the buff's bonus. Nothing without a buff.",
        "hours": 250,
        "rule": ("resonance", 20),
    },
    "vanguard": {
        "name": "VANGUARD",
        "tagline": "+25% raid damage, no counter-attack",
        "detail": "Logs in its category hit a BOSS RAID 25% harder, and the boss can't counter-attack those hits. Earns no extra BITS.",
        "hours": 400,
        "rule": ("raid",),
    },
    "homecoming": {
        "name": "HOMECOMING",
        "tagline": "+30% on the first log back after 3 days",
        "detail": "The first log of 30 minutes or more back in its category after 3 or more days without one earns +30% BITS.",
        "hours": 600,
        "rule": ("return", 30, 3, 30),
    },
}


class BlessingError(Exception):
    pass


# ==========================================
# Bonuses
# ==========================================


def _base(minutes):
    return minutes * BITS_PER_HOUR / 60


def _share(minutes, percent):
    """`percent` of a log's base BITS, at least 1 when the log earns any."""
    if minutes <= 0 or percent <= 0:
        return 0
    return max(1, round(_base(minutes) * percent / 100))


def _earlier(log):
    """The user's other logs committed before this one (two committed in the
    same instant go in the order they were saved)."""
    others = StudyLog.objects.filter(user=log.user).exclude(pk=log.pk)
    if log.created_at is None:
        return others
    return others.filter(Q(created_at__lt=log.created_at) | Q(created_at=log.created_at, pk__lt=log.pk))


def _returns(log, idle):
    """Whether `log` comes back to its category after `idle` days away: it was
    studied before, but not in the `idle` days before the log's date."""
    logs = StudyLog.objects.filter(user=log.user, category_id=log.category_id, date__lt=log.date).exclude(pk=log.pk)
    return logs.exists() and not logs.filter(date__gte=log.date - timedelta(days=idle)).exists()


def _target_reached(log, bonus):
    """TARGET LOCK: whether this log is the one that brings its category up to
    its weekly target (the week holding the log's date), and the week hasn't
    paid already."""
    category = log.category
    if category is None or not category.weekly_target_hours:
        return False
    first = week_start_date(log.date, user_week_start(log.user))
    week = StudyLog.objects.filter(
        user=log.user, category_id=log.category_id, date__gte=first, date__lt=first + timedelta(days=7)
    ).exclude(pk=log.pk)
    if week.filter(blessing="target_lock", blessing_bits__gte=bonus).exists():
        return False
    before = _earlier(log).filter(pk__in=week.values("pk")).aggregate(m=Sum("duration_minutes"))["m"] or 0
    goal = category.weekly_target_hours * 60
    return before < goal <= before + log.duration_minutes


def bonus_for(blessing_id, log):
    """What `blessing_id` adds to `log` (0 when its condition doesn't hold)."""
    spec = BLESSINGS.get(blessing_id)
    if spec is None or log.category_id is None:
        return 0
    kind, *args = spec["rule"]
    minutes = log.duration_minutes
    if kind == "long":
        for least, percent in args[0]:
            if minutes >= least:
                return min(MAX_BONUS, _share(minutes, percent))
        return 0
    if kind == "short":
        percent, low, high, per_day, step = args
        if not low <= minutes <= high:
            return 0
        earlier = (
            _earlier(log)
            .filter(date=log.date, category_id=log.category_id, duration_minutes__gte=low, duration_minutes__lte=high)
            .count()
        )
        if earlier >= per_day:
            return 0
        rounded = math.ceil(minutes / step) * step
        return min(MAX_BONUS, math.floor(_base(rounded)) - math.floor(_base(minutes)) + _share(minutes, percent))
    if kind == "target":
        return args[0] if _target_reached(log, args[0]) else 0
    if kind == "timer":
        return min(MAX_BONUS, _share(minutes, args[0])) if log.via_timer else 0
    if kind == "first_of_day":
        percent, least = args
        if minutes < least or _earlier(log).filter(date=log.date).exists():
            return 0
        return min(MAX_BONUS, _share(minutes, percent))
    if kind == "resonance":
        bonus = log.bonus_bits or 0
        return min(MAX_BONUS, max(1, round(bonus * args[0] / 100))) if bonus > 0 else 0
    if kind == "return":
        percent, idle, least = args
        if minutes < least or not _returns(log, idle):
            return 0
        if _earlier(log).filter(date=log.date, category_id=log.category_id).exists():
            return 0
        return min(MAX_BONUS, _share(minutes, percent))
    return 0


# ==========================================
# Unlocks and bindings
# ==========================================


def hours_logged(user):
    return (StudyLog.objects.filter(user=user).aggregate(m=Sum("duration_minutes"))["m"] or 0) // 60


def is_unlocked(user, blessing_id, hours=None):
    spec = BLESSINGS.get(blessing_id)
    if spec is None:
        return False
    return (hours_logged(user) if hours is None else hours) >= spec["hours"]


def _clean(profile, user):
    """The profile's bindings that still stand: known blessings on the user's
    own in-progress categories, one blessing per category."""
    raw = profile.blessing_bindings if profile and isinstance(profile.blessing_bindings, dict) else {}
    wanted = {}
    for blessing_id, cat_id in raw.items():
        if blessing_id in BLESSINGS and isinstance(cat_id, int) and not isinstance(cat_id, bool):
            wanted[blessing_id] = cat_id
    open_cats = set(
        Category.objects.filter(user=user, completed_at__isnull=True, pk__in=wanted.values()).values_list(
            "pk", flat=True
        )
    )
    out, taken = {}, set()
    for blessing_id in BLESSINGS:  # catalog order decides a (corrupt) tie
        cat_id = wanted.get(blessing_id)
        if cat_id in open_cats and cat_id not in taken:
            out[blessing_id] = cat_id
            taken.add(cat_id)
    return out


def bindings(user, profile=None):
    """{blessing_id: category_id} of the bindings that still stand."""
    profile = profile or UserProfile.objects.filter(user=user).first()
    return _clean(profile, user)


def prune(user):
    """Lets go of blessings whose category was deleted or marked DONE (no
    rest is owed for that), and of cooldowns already over."""
    with transaction.atomic():
        profile = UserProfile.objects.select_for_update().filter(user=user).first()
        if profile is None:
            return
        _prune_locked(profile, user, timezone.now())


def _prune_locked(profile, user, now):
    clean = _clean(profile, user)
    rests = _cooldowns(profile, now)
    changed = []
    if clean != (profile.blessing_bindings or {}):
        profile.blessing_bindings = clean
        changed.append("blessing_bindings")
    stored = {k: v.isoformat() for k, v in rests.items()}
    if stored != (profile.blessing_cooldowns or {}):
        profile.blessing_cooldowns = stored
        changed.append("blessing_cooldowns")
    if changed:
        profile.save(update_fields=changed)
    return clean, rests


def _cooldowns(profile, now):
    """{blessing_id: when it may be bound again} for those still resting."""
    out = {}
    raw = profile.blessing_cooldowns if profile and isinstance(profile.blessing_cooldowns, dict) else {}
    for blessing_id, until in raw.items():
        if blessing_id not in BLESSINGS or not isinstance(until, str):
            continue
        try:
            moment = datetime.fromisoformat(until)
        except ValueError:
            continue
        if timezone.is_naive(moment):
            moment = timezone.make_aware(moment)
        if moment > now:
            out[blessing_id] = moment
    return out


def bind(user, blessing_id, category_id, now=None):
    """Binds an open blessing to one of the user's in-progress categories, or
    raises BlessingError."""
    now = now or timezone.now()
    spec = BLESSINGS.get(blessing_id)
    if spec is None:
        raise BlessingError("Unknown blessing.")
    if isinstance(category_id, bool):
        raise BlessingError("Unknown category.")
    try:
        category_id = int(category_id)
    except (TypeError, ValueError):
        raise BlessingError("Pick a category.")
    with transaction.atomic():
        profile, _ = UserProfile.objects.select_for_update().get_or_create(user=user)
        current, rests = _prune_locked(profile, user, now)
        if not is_unlocked(user, blessing_id):
            raise BlessingError(f"{spec['name']} opens after {spec['hours']:,} hours of study.")
        category = Category.objects.filter(user=user, pk=category_id, completed_at__isnull=True).first()
        if category is None:
            raise BlessingError("Unknown category.")
        if current.get(blessing_id) == category.pk:
            return
        if blessing_id in current:
            raise BlessingError(f"{spec['name']} is already bound to another category. Unbind it first.")
        holder = next((b for b, c in current.items() if c == category.pk), None)
        if holder:
            raise BlessingError(f"[{category.code}] already holds {BLESSINGS[holder]['name']}. Unbind it first.")
        if blessing_id in rests:
            until = timezone.localtime(rests[blessing_id])
            raise BlessingError(f"{spec['name']} is resting until {until:%m/%d %H:%M}.")
        profile.blessing_bindings = {**current, blessing_id: category.pk}
        profile.save(update_fields=["blessing_bindings"])


def unbind(user, blessing_id, now=None):
    """Takes a blessing off its category; it rests COOLDOWN_HOURS."""
    now = now or timezone.now()
    spec = BLESSINGS.get(blessing_id)
    if spec is None:
        raise BlessingError("Unknown blessing.")
    with transaction.atomic():
        profile, _ = UserProfile.objects.select_for_update().get_or_create(user=user)
        current, rests = _prune_locked(profile, user, now)
        if blessing_id not in current:
            raise BlessingError(f"{spec['name']} isn't bound to a category.")
        del current[blessing_id]
        rests[blessing_id] = now + timedelta(hours=COOLDOWN_HOURS)
        profile.blessing_bindings = current
        profile.blessing_cooldowns = {k: v.isoformat() for k, v in rests.items()}
        profile.save(update_fields=["blessing_bindings", "blessing_cooldowns"])


# ==========================================
# Logs
# ==========================================


def bound_to(user, category_id, profile=None):
    """The open blessing bound to this category, or ""."""
    if category_id is None:
        return ""
    for blessing_id, cat_id in bindings(user, profile).items():
        if cat_id == category_id and is_unlocked(user, blessing_id):
            return blessing_id
    return ""


def apply_to_new_log(log):
    """Called once per committed log (StudyLogViewSet.perform_create), after
    the buff has paid (RESONANCE reads it). Returns the bonus."""
    blessing_id = bound_to(log.user, log.category_id)
    if not blessing_id:
        return 0
    bonus = bonus_for(blessing_id, log)
    log.blessing = blessing_id
    log.blessing_bits = bonus
    log.save(update_fields=["blessing", "blessing_bits"])
    return bonus


def on_log_edited(log):
    """A log's minutes changed: its bonus again, under the blessing it was committed with."""
    if not log.blessing or log.blessing not in BLESSINGS:
        return  # none, or one that has since left the list: it keeps what it earned
    bonus = bonus_for(log.blessing, log)
    if bonus != log.blessing_bits:
        log.blessing_bits = bonus
        log.save(update_fields=["blessing_bits"])


def crit_minutes(log, default):
    """The minutes a log needs to land a raid critical (CHRONO SYNC lowers it)."""
    if log.blessing == "chrono_sync" and log.via_timer:
        return min(default, CHRONO_CRIT_MINUTES)
    return default


def raid_power(log):
    """(damage multiplier, whether the boss may counter) a log carries into a raid."""
    if log.blessing == "vanguard":
        return VANGUARD_POWER, False
    return 1.0, True


# ==========================================
# Shop state
# ==========================================


def state(user, now=None):
    """The BLESSINGS section of the shop."""
    now = now or timezone.now()
    hours = hours_logged(user)
    profile = UserProfile.objects.filter(user=user).first()
    if profile is not None:
        with transaction.atomic():
            locked = UserProfile.objects.select_for_update().get(pk=profile.pk)
            current, rests = _prune_locked(locked, user, now)
    else:
        current, rests = {}, {}
    cats = {
        c.pk: {"id": c.pk, "code": c.code, "name": c.name, "color": c.color}
        for c in Category.objects.filter(pk__in=current.values())
    }
    earned = StudyLog.objects.filter(user=user).aggregate(b=Sum("blessing_bits"))["b"] or 0
    return {
        "hours": hours,
        "earned": earned,
        "cooldown_hours": COOLDOWN_HOURS,
        "bound": sum(1 for b in current if hours >= BLESSINGS[b]["hours"]),
        "items": [
            {
                "id": blessing_id,
                "name": spec["name"],
                "effect": spec["tagline"],
                "detail": spec["detail"],
                "hours": spec["hours"],
                "open": hours >= spec["hours"],
                "category": cats.get(current.get(blessing_id)),
                "cooling_until": rests[blessing_id].isoformat() if blessing_id in rests else None,
            }
            for blessing_id, spec in BLESSINGS.items()
        ],
    }
