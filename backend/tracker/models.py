from django.conf import settings
from django.db import models
from django.utils import timezone


def monthly_to_weekly_hours(monthly_hours):
    """Monthly target -> equivalent weekly target (12 months / 52 weeks), clamped to 1..168."""
    return max(1, min(168, round(monthly_hours * 12 / 52)))


class UserProfile(models.Model):
    """
    Extended profile settings for a User, including hybrid avatar customization
    (color accent, preset icon, or compressed base64 Data URL image stored in DB),
    the account-wide Surface Theme preference, UI language / time zone, the
    first day of the user's calendar week, Chronometer Theme and self-declared
    user statuses (role / market tags).
    """

    WEEK_START_MONDAY = "mon"
    WEEK_START_SUNDAY = "sun"
    WEEK_START_CHOICES = [
        (WEEK_START_MONDAY, "Monday"),
        (WEEK_START_SUNDAY, "Sunday"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    avatar_color = models.CharField(max_length=20, default="#10b981")
    avatar_preset = models.CharField(max_length=30, default="initial")
    avatar_image = models.TextField(blank=True, default="")
    # Selected Surface Theme Pair id (e.g. 'monolith'), synced across devices.
    # Blank means the user has never picked one on any device yet.
    surface_theme = models.CharField(max_length=64, blank=True, default="")
    # UI language ('en' / 'ja'). Blank = never chosen; the client default applies.
    language = models.CharField(max_length=8, blank=True, default="")
    # IANA time zone name (e.g. 'Asia/Tokyo') used to render the user's UTC
    # timestamps and to decide their "today". Blank = not set yet.
    timezone = models.CharField(max_length=64, blank=True, default="")
    # First day of the calendar week that weekly totals / targets reset on.
    week_start = models.CharField(
        max_length=3, choices=WEEK_START_CHOICES, default=WEEK_START_MONDAY
    )
    # Selected Chronometer Theme id (frontend catalog). Blank = default face.
    chrono_theme = models.CharField(max_length=64, blank=True, default="")
    # Up to 4 status ids (e.g. ['style_night_owl', 'fuel_coffee']), ordered as picked.
    user_statuses = models.JSONField(default=list, blank=True)
    # Chronometer weather widget, synced like the Surface Theme. Blank theme
    # = never synced from any device yet; blank unit = pick from time zone.
    # (Precise location coordinates are deliberately NOT stored here.)
    weather_theme = models.CharField(max_length=32, blank=True, default="")
    weather_unit = models.CharField(max_length=1, blank=True, default="")
    # null = never chosen on any device (first sync adopts the device's value).
    weather_hidden = models.BooleanField(null=True, blank=True, default=None)
    # UI font theme and Ambient Mode overlay ids (frontend catalogs, unlocks
    # decided client-side like chrono_theme). Blank = never synced yet.
    ui_font = models.CharField(max_length=32, blank=True, default="")
    ambient_theme = models.CharField(max_length=32, blank=True, default="")
    # Elapsed-time readout on the Ambient overlay. null = never chosen.
    ambient_clock = models.BooleanField(null=True, blank=True, default=None)
    # Mouse cursor id (frontend catalog; unlocks decided client-side like
    # chrono_theme). Blank = never synced yet.
    cursor_theme = models.CharField(max_length=32, blank=True, default="")
    # MY ROOM: {'wall', 'floor', 'items': [{'id', 'x', 'y'}]} (see furniture.py);
    # empty until the user first saves, which reads as the default room.
    room_layout = models.JSONField(default=dict, blank=True)
    # MY ROOM's five rooms (furniture.ROOM_SLOTS): [{'name', 'layout',
    # 'saved', 'saved_at'}]. room_layout above is always the live layout of
    # room `room_active_slot`; the others keep theirs here, and 'saved' is
    # each room's SAVE checkpoint. Empty until the user first uses them.
    room_slots = models.JSONField(default=list, blank=True)
    room_active_slot = models.PositiveSmallIntegerField(default=0)
    # The furniture shop's reserve: one piece taken from the lineup that
    # stays buyable after it rotates out (furniture.reserved_piece). Blank =
    # nothing on hold; cleared when the piece is bought.
    shop_reserve = models.CharField(max_length=32, blank=True, default="")
    # BLESSINGS (blessings.py): which in-progress category each blessing is
    # bound to ({blessing_id: category_id}, one category per blessing and one
    # blessing per category), and when each blessing taken off a category may
    # be bound again ({blessing_id: ISO timestamp}).
    blessing_bindings = models.JSONField(default=dict, blank=True)
    blessing_cooldowns = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User Profile"
        verbose_name_plural = "User Profiles"

    def __str__(self):
        return f"Profile ({self.user.username})"


class Category(models.Model):
    """
    Study category model, linked to a specific user.
    Example: [BACK] Backend & Architecture (#10b981) - Target: 9 hrs/week

    Inactive categories keep their history (logs, analytics) but no longer
    carry a weekly target; they're parked rather than deleted.

    Completed categories (completed_at set) are finished one-off goals such
    as a driving-licence exam: hidden from the registry and the log form,
    but their logs still count everywhere in analytics.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="categories"
    )
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=10)  # e.g., 'BACK', 'ELEC', 'NET'
    color = models.CharField(max_length=20, default="#10b981")  # Hex color string
    # Target per calendar week (starting on the user's week_start day, in
    # their time zone); resets at 00:00 on that day.
    weekly_target_hours = models.PositiveIntegerField(default=5)
    is_active = models.BooleanField(default=True)
    # null = in progress; set = marked DONE at that moment.
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Category"
        verbose_name_plural = "Categories"
        ordering = ["code", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "code"], name="unique_user_category_code"
            )
        ]

    def __str__(self):
        return f"[{self.code}] {self.name} ({self.user.username})"


class StudyLog(models.Model):
    """
    Individual study session log recorded either manually or via stopwatch.
    Linked to a user and optionally to a Category.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_logs"
    )
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs"
    )
    date = models.DateField(default=timezone.localdate)
    duration_minutes = models.PositiveIntegerField(default=60)
    topic = models.CharField(max_length=255, blank=True)
    is_public_to_hub = models.BooleanField(
        default=True,
        help_text="Flag to indicate if this log is public to the portfolio/hub aggregator",
    )
    # Opt-out (admin-only) flag for the rikutomikado.tech feed at
    # /api/portfolio/feed/. Independent from is_public_to_hub.
    is_public_to_portfolio = models.BooleanField(
        default=True,
        help_text="Flag to include this log in the rikutomikado.tech portfolio feed",
    )
    # Extra BITS a shop buff paid on top of the base rate when this log was
    # committed (see economy.py); the base rate itself is never stored.
    bonus_bits = models.PositiveIntegerField(default=0)
    bonus_item = models.CharField(max_length=32, blank=True)
    # BLESSINGS (blessings.py): what the blessing bound to the log's category
    # added at commit, and which. Settled then: rebinding never rewrites it.
    blessing_bits = models.PositiveIntegerField(default=0)
    blessing = models.CharField(max_length=32, blank=True, default="")
    # Committed from the TIMER (stopwatch) rather than entered by hand: CHRONO
    # SYNC and the timer-only challenges read it.
    via_timer = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Study Log"
        verbose_name_plural = "Study Logs"
        ordering = ["-date", "-created_at"]

    def __str__(self):
        cat_code = self.category.code if self.category else "N/A"
        return f"{self.date} [{cat_code}] {self.duration_minutes}m - {self.topic[:30]}"

    @property
    def duration_hours(self):
        return round(self.duration_minutes / 60, 2)


class BitPurchase(models.Model):
    """
    One shop purchase: the BITS ledger's only debit (balance = derived
    earnings + sum(payout) - sum of (price - refunded + struck)). A buff's live state rides on the same row:
    it applies to logs committed before expires_at while it still has
    minutes / uses left (null = that limit does not apply).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bit_purchases"
    )
    item_id = models.CharField(max_length=32)
    price = models.PositiveIntegerField()
    expires_at = models.DateTimeField(null=True, blank=True)
    remaining_minutes = models.PositiveIntegerField(null=True, blank=True)
    remaining_uses = models.PositiveIntegerField(null=True, blank=True)
    bonus_earned = models.PositiveIntegerField(default=0)
    # BITS handed back when the buff was cancelled early (see
    # economy.cancel_buff); the ledger counts price - refunded as spent.
    refunded = models.PositiveIntegerField(default=0)
    # CATEGORY LOCK: the only category whose logs it pays on. Deleting the
    # category leaves the buff paying on nothing (it is not re-targeted).
    category = models.ForeignKey(
        "Category", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Set when the buff was rolled from a MYSTERY CRATE (the crate's id);
    # item_id is then the buff it rolled and price the crate's.
    via = models.CharField(max_length=32, blank=True, default="")
    # Which edition of the buff rules the purchase runs on (economy.BUFFS vs
    # LEGACY_BUFFS): purchases made before the November rework stay on 1, so
    # a running buff never changes under its owner.
    rules = models.PositiveSmallIntegerField(default=2)
    # Per-buff bookkeeping for the reworked buffs (EARLY BIRD's mornings,
    # NIGHT SHIFT's nights and level) and the CHALLENGES (a raid's hits, a
    # duel's prize, the outcome; see challenges.py).
    state = models.JSONField(default=dict, blank=True)
    # What a CHALLENGE paid back when it was settled (loot, prize, refund on
    # a tie); counted as earned by the ledger (economy.bits_summary).
    payout = models.PositiveIntegerField(default=0)
    # What a raid boss's attacks took (see challenges.py); the ledger counts it
    # as spent.
    struck = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "BITS Purchase"
        verbose_name_plural = "BITS Purchases"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self):
        return f"{self.user} {self.item_id} -{self.price}"
