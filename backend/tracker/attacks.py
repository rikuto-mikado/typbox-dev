"""
ATTACKS: what a BOSS RAID takes back, off its bounty.

A boss attacks on a clock (challenges.raid_attacks), whatever you do, and it
COUNTERs every log that lands on it (its attack's `counter`, at the moment the
log was committed; not the blow that brings it down). Blows never touch the
wallet: what they land is kept in the raid's BitPurchase.struck and comes off
the loot when the boss goes down (challenges._down_loot), never below the
stake. An escaped boss keeps the stake and takes nothing more.

A hit that carried a VANGUARD blessing (blessings.py) draws no counter: its
event is marked `nocounter` when it lands.

Nothing here is stored: what the raids have taken is replayed from their
attacks and hits each time, so a deleted or edited log, a reset or an import
all come out the same. Raids that fight this way carry state['attack']['hp']
(the name is from when blows took HP first).
"""

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from .models import BitPurchase, UserProfile


def _parse(raw):
    try:
        moment = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return moment if timezone.is_aware(moment) else timezone.make_aware(moment)


def replayed_raids(user):
    from . import challenges

    return [
        p
        for p in BitPurchase.objects.filter(user=user, item_id__startswith=challenges.RAID_PREFIX).order_by(
            "created_at", "id"
        )
        if ((p.state or {}).get("attack") or {}).get("hp")
    ]


def replay(user, now=None):
    """Runs the raids' blows up to `now`. Returns {'struck': {purchase id:
    BITS}, 'events': [...] (the last ones), 'landed': {blow key: BITS}}."""
    from . import challenges

    now = now or timezone.now()
    blows = []
    for p in replayed_raids(user):
        upto = min(now, p.expires_at) if p.expires_at else now
        for attack in challenges.raid_attacks(p, upto):
            if attack["dmg"]:
                blows.append((attack["at"], p, attack["dmg"], False, attack["at"].isoformat()))
        counter = ((p.state or {}).get("attack") or {}).get("counter", 0)
        landed = [e for e in (p.state or {}).get("events", []) if e.get("dmg")]
        if (p.state or {}).get("outcome") == "down" and landed:
            landed = landed[:-1]
        for e in landed if counter else []:
            moment = _parse(e.get("at"))
            if moment and moment <= upto:
                # VANGUARD: the hit went in under its guard.
                dmg = 0 if e.get("nocounter") else counter
                blows.append((moment, p, dmg, True, f"c{e.get('log')}"))
    struck = {}
    events = []
    landed_by = {}
    for moment, purchase, dmg, is_counter, key in sorted(blows, key=lambda b: b[0]):
        kind = "counter" if is_counter else "attack"
        landed_by[f"{purchase.pk}:{key}"] = dmg
        if not dmg:
            events.append({"at": moment, "kind": "negated", "of": kind, "bits": 0, "dmg": 0, "name": purchase.item_id})
            continue
        struck[purchase.pk] = struck.get(purchase.pk, 0) + dmg
        events.append({"at": moment, "kind": kind, "bits": dmg, "dmg": dmg, "name": purchase.item_id})
    return {"struck": struck, "events": events[-16:], "landed": landed_by}


def sync(user, now=None):
    """Brings what the raids have taken off their bounties up to date."""
    now = now or timezone.now()
    with transaction.atomic():
        UserProfile.objects.select_for_update().get_or_create(user=user)
        raids = replayed_raids(user)
        if not raids:
            return
        result = replay(user, now)
        for p in raids:
            struck = result["struck"].get(p.pk, 0)
            if struck != p.struck:
                p.struck = struck
                p.save(update_fields=["struck"])


def counter_landed(user, purchase, log_id, now):
    """BITS the counter to this log took off the bounty, after a sync."""
    sync(user, now)
    return replay(user, now)["landed"].get(f"{purchase.pk}:c{log_id}", 0)


def serialize(user, now=None):
    """The last blows the raids dealt."""
    now = now or timezone.now()
    result = replay(user, now)
    return {"events": [{**e, "at": e["at"].isoformat()} for e in reversed(result["events"])]}
