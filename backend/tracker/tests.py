import json
import re
import tempfile
from datetime import date, datetime, timedelta, timezone as dt_timezone
from importlib import import_module
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless
from zoneinfo import ZoneInfo

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Category, StudyLog, UserProfile, monthly_to_weekly_hours
from .furniture import (
    DEFAULT_LAYOUT,
    FURNITURE,
    SHOP_ROTATION,
    art_of,
    lineup_for,
    shop_lineup,
    shop_week,
)
from .economy import BUFFS
from .furniture import STARTER_PACK_PRICE, STARTER_PACK_VALUE, STARTER_PACKS, pack_piece_ids, validate_layout
from .festival_pass import cursor_id as festival_cursor_id
from .festivals import FESTIVALS as FESTIVAL_LIST
from .challenges import (
    INVERT_AT,
    INVERTED_RAIDS,
    INVERTED_RIVALS,
    RAIDS,
    RIVALS,
    rival_day,
)
from .backup import restore_economy
from .models import BitPurchase, MarketDay, TradeOrder
from . import blessings, charms, trade
from .serializers import MAX_USER_STATUSES, USER_STATUS_IDS

User = get_user_model()


def open_the_shop(user):
    """Past the starter pack: furniture on the account, without any piece a test might buy."""
    BitPurchase.objects.create(user=user, item_id="wall_plain", price=0)

# The status catalog lives in the frontend; the backend keeps a copy of its ids.
FRONTEND_USER_STATUS_TS = (
    Path(settings.BASE_DIR).parent / "frontend" / "src" / "userStatus.ts"
)
# Pixel art for every furniture piece, keyed by catalog id: roomArt.ts and
# the themed packs (roomArt<Pack>.ts).
FRONTEND_ROOM_ART_TS = (
    Path(settings.BASE_DIR).parent / "frontend" / "src" / "roomArt.ts"
)


def without_festival_pass(cls):
    """Most tests read the shop on whatever date they run: keep the bar's rewards
    out of their balances (FestivalPassTests covers them)."""
    for name in ("sync_current", "sweep"):
        cls = mock.patch(f"tracker.festival_pass.{name}", new=lambda *a, **k: None)(cls)
    return cls


@without_festival_pass
class SurfaceThemeSyncTests(APITestCase):
    """
    The selected Surface Theme is stored on the account (UserProfile) so it
    follows the user across devices via GET/PATCH /api/auth/me/.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_me_returns_blank_surface_theme_by_default(self):
        res = self.client.get("/api/auth/me/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["surface_theme"], "")

    def test_patch_surface_theme_persists_to_profile(self):
        res = self.client.patch(
            "/api/auth/me/", {"surface_theme": "cement-chalk-dust"}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["surface_theme"], "cement-chalk-dust")
        self.assertEqual(
            UserProfile.objects.get(user=self.user).surface_theme, "cement-chalk-dust"
        )

        # A second "device" (fresh request) sees the same value.
        res = self.client.get("/api/auth/me/")
        self.assertEqual(res.data["surface_theme"], "cement-chalk-dust")

    def test_patch_surface_theme_does_not_touch_other_profile_fields(self):
        self.client.patch("/api/auth/me/", {"avatar_color": "#3b82f6"}, format="json")
        self.client.patch("/api/auth/me/", {"surface_theme": "monolith"}, format="json")
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.avatar_color, "#3b82f6")
        self.assertEqual(profile.surface_theme, "monolith")
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "operator")

    def test_patch_surface_theme_rejects_malformed_id(self):
        for bad in ("<script>", "has space", "-leading-dash", "x" * 65):
            res = self.client.patch(
                "/api/auth/me/", {"surface_theme": bad}, format="json"
            )
            self.assertEqual(res.status_code, 400, bad)
        self.assertFalse(
            UserProfile.objects.filter(user=self.user)
            .exclude(surface_theme="")
            .exists()
        )

    def test_patch_surface_theme_normalizes_case(self):
        res = self.client.patch(
            "/api/auth/me/", {"surface_theme": "  Monolith "}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["surface_theme"], "monolith")

    def test_surface_theme_requires_authentication(self):
        self.client.force_authenticate(user=None)
        res = self.client.patch(
            "/api/auth/me/", {"surface_theme": "monolith"}, format="json"
        )
        self.assertEqual(res.status_code, 401)


@without_festival_pass
class LanguageTimezoneSettingsTests(APITestCase):
    """
    UI language and time zone live on the account (UserProfile) so they
    follow the user to every device and the next sign-in.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_defaults_are_blank(self):
        res = self.client.get("/api/auth/me/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["language"], "")
        self.assertEqual(res.data["timezone"], "")

    def test_patch_language_and_timezone_persist(self):
        res = self.client.patch(
            "/api/auth/me/", {"language": "ja", "timezone": "Asia/Tokyo"}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.language, "ja")
        self.assertEqual(profile.timezone, "Asia/Tokyo")
        res = self.client.get("/api/auth/me/")
        self.assertEqual(
            (res.data["language"], res.data["timezone"]), ("ja", "Asia/Tokyo")
        )

    def test_language_is_normalized_and_validated(self):
        res = self.client.patch("/api/auth/me/", {"language": " JA "}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["language"], "ja")
        res = self.client.patch("/api/auth/me/", {"language": "fr"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(UserProfile.objects.get(user=self.user).language, "ja")

    def test_unknown_timezone_is_rejected(self):
        for bad in ("Mars/Olympus_Mons", "JST", "../../etc/passwd", "x" * 65):
            res = self.client.patch("/api/auth/me/", {"timezone": bad}, format="json")
            self.assertEqual(res.status_code, 400, bad)
        self.assertFalse(
            UserProfile.objects.filter(user=self.user).exclude(timezone="").exists()
        )

    def test_patching_region_keeps_other_profile_fields(self):
        self.client.patch("/api/auth/me/", {"surface_theme": "monolith"}, format="json")
        self.client.patch("/api/auth/me/", {"timezone": "Europe/London"}, format="json")
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.surface_theme, "monolith")
        self.assertEqual(profile.timezone, "Europe/London")


@without_festival_pass
class StudyLogTimestampTests(APITestCase):
    """
    Log timestamps are stored and served in UTC; only the client converts
    them to the user's zone. Existing records are untouched by the setting.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        self.category = Category.objects.create(user=self.user, name="Dev", code="DEV")

    def test_created_at_is_serialized_as_utc(self):
        res = self.client.post(
            "/api/logs/",
            {
                "category": self.category.id,
                "date": "2026-10-19",
                "duration_minutes": 30,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.data["created_at"].endswith("Z"), res.data["created_at"])

    def test_changing_timezone_does_not_alter_stored_logs(self):
        log = StudyLog.objects.create(
            user=self.user,
            category=self.category,
            date=date(2026, 1, 5),
            duration_minutes=45,
        )
        before = StudyLog.objects.get(pk=log.pk).created_at
        self.client.patch(
            "/api/auth/me/", {"timezone": "Pacific/Kiritimati"}, format="json"
        )
        after = StudyLog.objects.get(pk=log.pk)
        self.assertEqual(after.created_at, before)
        self.assertEqual(after.date, date(2026, 1, 5))

    def test_missing_date_defaults_to_users_local_day(self):
        # Kiritimati is UTC+14: around UTC midnight it is already "tomorrow".
        UserProfile.objects.create(user=self.user, timezone="Pacific/Kiritimati")
        fixed_now = datetime(2026, 10, 19, 12, 0, tzinfo=dt_timezone.utc)
        with mock.patch("django.utils.timezone.now", return_value=fixed_now):
            res = self.client.post(
                "/api/logs/",
                {"category": self.category.id, "duration_minutes": 30},
                format="json",
            )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["date"], "2026-10-20")

    def test_import_backup_preserves_original_created_at(self):
        res = self.client.post(
            "/api/logs/import-backup/",
            {
                "categories": [],
                "logs": [
                    {
                        "categoryCode": "DEV",
                        "date": "2025-03-01",
                        "durationMinutes": 60,
                        "createdAt": "2025-03-01T09:22:00Z",
                    },
                    {
                        "categoryCode": "DEV",
                        "date": "2025-03-02",
                        "durationMinutes": 30,
                    },
                ],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        restored = StudyLog.objects.get(user=self.user, date=date(2025, 3, 1))
        self.assertEqual(
            restored.created_at, datetime(2025, 3, 1, 9, 22, tzinfo=dt_timezone.utc)
        )
        self.assertIsNotNone(
            StudyLog.objects.get(user=self.user, date=date(2025, 3, 2)).created_at
        )


@without_festival_pass
class ResetAndImportTests(APITestCase):
    """Reset wipes logs and categories; re-importing a backup never inflates totals."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        self.category = Category.objects.create(
            user=self.user, name="Dev", code="DEV", weekly_target_hours=9
        )
        StudyLog.objects.create(
            user=self.user,
            category=self.category,
            date=date(2026, 10, 1),
            duration_minutes=90,
        )

    def _backup(self):
        return {
            "categories": [
                {
                    "code": "DEV",
                    "name": "Dev",
                    "color": "#10b981",
                    "weeklyTargetHours": 12,
                }
            ],
            "logs": [
                {
                    "categoryCode": "DEV",
                    "date": "2026-10-01",
                    "durationMinutes": 60,
                    "createdAt": "2026-10-01T09:00:00.123456Z",
                },
                {
                    "categoryCode": "DEV",
                    "date": "2026-10-01",
                    "durationMinutes": 60,
                    "createdAt": "2026-10-01T11:00:00Z",
                },
            ],
        }

    def test_clear_all_removes_logs_and_categories_but_keeps_account(self):
        res = self.client.delete("/api/logs/clear-all/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.data, {"deleted": 1, "deleted_categories": 1, "deleted_purchases": 0}
        )
        self.assertFalse(StudyLog.objects.filter(user=self.user).exists())
        self.assertFalse(Category.objects.filter(user=self.user).exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_reset_starts_the_bits_economy_over(self):
        # 100h earned, a buff bought and paid out, a furniture piece owned
        # and placed: all of it goes with the reset.
        StudyLog.objects.filter(user=self.user).update(duration_minutes=6000)
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": "overclock"}, format="json"
            ).status_code,
            201,
        )
        self.client.post(
            "/api/logs/",
            {
                "category": None,
                "date": "2026-10-30",
                "duration_minutes": 120,
                "topic": "",
            },
            format="json",
        )
        self.assertTrue(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists()
        )
        piece = next(i for i, s in FURNITURE.items() if s["tier"] == 1)
        BitPurchase.objects.create(
            user=self.user, item_id=piece, price=FURNITURE[piece]["price"]
        )
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.room_layout = {**DEFAULT_LAYOUT, "items": []}
        profile.save()

        res = self.client.delete("/api/logs/clear-all/")
        self.assertEqual(res.data["deleted_purchases"], 2)
        self.assertFalse(BitPurchase.objects.filter(user=self.user).exists())
        profile.refresh_from_db()
        self.assertEqual(profile.room_layout, {})
        state = self.client.get("/api/bits/").data
        self.assertEqual(
            state["bits"],
            {"balance": 0, "earned": 0, "spent": 0, "payouts": 0, "trade": 0, "bank": 0, "per_hour": 100},
        )
        self.assertIsNone(state["active_buff"])
        room = self.client.get("/api/room/").data
        self.assertEqual(room["layout"], DEFAULT_LAYOUT)
        self.assertNotIn(piece, room["inventory"])

    def test_bits_reset_keeps_logs_and_categories(self):
        # 100h + a buff paid out + a furniture piece placed: BITS and the
        # room start over, but every log and category stays.
        StudyLog.objects.filter(user=self.user).update(duration_minutes=6000)
        self.client.post("/api/bits/buy/", {"item_id": "overclock"}, format="json")
        self.client.post(
            "/api/logs/",
            {
                "category": self.category.pk,
                "date": "2026-10-30",
                "duration_minutes": 120,
                "topic": "",
            },
            format="json",
        )
        self.assertTrue(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists()
        )
        piece = next(i for i, s in FURNITURE.items() if s["tier"] == 1)
        BitPurchase.objects.create(
            user=self.user, item_id=piece, price=FURNITURE[piece]["price"]
        )
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.room_layout = {**DEFAULT_LAYOUT, "items": []}
        profile.save()

        res = self.client.post("/api/bits/reset/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["deleted_purchases"], 2)
        self.assertEqual(res.data["cleared_bonus_logs"], 1)
        # 6,120 min = 10,200 BITS at the base rate, nothing spent.
        self.assertEqual(
            res.data["bits"],
            {
                "balance": 10200,
                "earned": 10200,
                "spent": 0,
                "payouts": 0,
                "trade": 0,
                "bank": 0,
                "per_hour": 100,
            },
        )
        self.assertIsNone(res.data["active_buff"])
        self.assertEqual(StudyLog.objects.filter(user=self.user).count(), 2)
        self.assertFalse(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists()
        )
        self.assertFalse(
            StudyLog.objects.exclude(bonus_item="").filter(user=self.user).exists()
        )
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())
        profile.refresh_from_db()
        self.assertEqual(profile.room_layout, {})
        room = self.client.get("/api/room/").data
        self.assertEqual(room["layout"], DEFAULT_LAYOUT)
        self.assertNotIn(piece, room["inventory"])
        # The shop works again straight away.
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": "overclock"}, format="json"
            ).status_code,
            201,
        )

    def test_bits_reset_only_touches_the_caller(self):
        other = User.objects.create_user(
            username="other", email="o@example.com", password="s3cure-pass-123"
        )
        StudyLog.objects.create(
            user=other, duration_minutes=600, bonus_bits=50, bonus_item="overclock"
        )
        BitPurchase.objects.create(user=other, item_id="overclock", price=800)
        self.client.post("/api/bits/reset/")
        self.assertTrue(BitPurchase.objects.filter(user=other).exists())
        self.assertTrue(StudyLog.objects.filter(user=other, bonus_bits=50).exists())

    def test_bits_reset_needs_login(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post("/api/bits/reset/").status_code, 401)

    def test_import_after_reset_pays_base_bits_only(self):
        StudyLog.objects.filter(user=self.user).update(
            bonus_bits=500, bonus_item="overclock"
        )
        self.client.delete("/api/logs/clear-all/")
        backup = self._backup()
        backup["logs"][0]["bonusBits"] = 999  # never trusted from a file
        self.client.post("/api/logs/import-backup/", backup, format="json")
        # 2 x 60 min = 200 BITS, no bonus carried over.
        self.assertEqual(self.client.get("/api/bits/").data["bits"]["balance"], 200)

    def test_import_after_reset_restores_backup_categories_exactly(self):
        self.client.delete("/api/logs/clear-all/")
        res = self.client.post(
            "/api/logs/import-backup/", self._backup(), format="json"
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["imported_logs"], 2)
        self.assertEqual(
            Category.objects.get(user=self.user, code="DEV").weekly_target_hours, 12
        )

    def test_reimporting_same_backup_adds_nothing(self):
        self.client.delete("/api/logs/clear-all/")
        self.client.post("/api/logs/import-backup/", self._backup(), format="json")
        res = self.client.post(
            "/api/logs/import-backup/", self._backup(), format="json"
        )
        self.assertEqual(res.data["imported_logs"], 0)
        self.assertEqual(res.data["skipped_logs"], 2)
        self.assertEqual(StudyLog.objects.filter(user=self.user).count(), 2)

    def test_unknown_category_code_is_not_credited_to_another_category(self):
        res = self.client.post(
            "/api/logs/import-backup/",
            {
                "categories": [],
                "logs": [
                    {
                        "categoryCode": "GONE",
                        "date": "2026-10-02",
                        "durationMinutes": 120,
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(res.data["imported_logs"], 1)
        self.assertIsNone(
            StudyLog.objects.get(user=self.user, date=date(2026, 10, 2)).category
        )
        self.assertEqual(StudyLog.objects.filter(category=self.category).count(), 1)


@without_festival_pass
class CategoryWeeklyTargetTests(APITestCase):
    """Category targets are weekly; inactive categories are parked, not deleted."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_create_with_weekly_target_defaults_active(self):
        res = self.client.post(
            "/api/categories/",
            {"name": "Math", "code": "MATH", "weekly_target_hours": 6},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["weekly_target_hours"], 6)
        self.assertTrue(res.data["is_active"])

    def test_weekly_target_bounds(self):
        for bad in (0, 169):
            res = self.client.post(
                "/api/categories/",
                {"name": "X", "code": f"X{bad}", "weekly_target_hours": bad},
                format="json",
            )
            self.assertEqual(res.status_code, 400, bad)

    def test_deactivate_keeps_target_and_logs(self):
        cat = Category.objects.create(
            user=self.user, name="Dev", code="DEV", weekly_target_hours=8
        )
        StudyLog.objects.create(
            user=self.user, category=cat, date=date(2026, 10, 1), duration_minutes=30
        )
        res = self.client.patch(
            f"/api/categories/{cat.id}/", {"is_active": False}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        cat.refresh_from_db()
        self.assertFalse(cat.is_active)
        self.assertEqual(cat.weekly_target_hours, 8)
        self.assertEqual(StudyLog.objects.filter(category=cat).count(), 1)

    def test_import_keeps_legacy_monthly_target_value_as_is(self):
        res = self.client.post(
            "/api/logs/import-backup/",
            {
                "categories": [
                    {"code": "OLD", "name": "Legacy", "monthlyTargetHours": 40},
                    {
                        "code": "NEW",
                        "name": "Current",
                        "weeklyTargetHours": 7,
                        "isActive": False,
                    },
                ],
                "logs": [],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(
            Category.objects.get(user=self.user, code="OLD").weekly_target_hours, 40
        )
        new = Category.objects.get(user=self.user, code="NEW")
        self.assertEqual((new.weekly_target_hours, new.is_active), (7, False))

    def test_legacy_monthly_field_still_works_during_rollout(self):
        # An old frontend (deployed separately, or an open tab) sends/reads monthly.
        res = self.client.post(
            "/api/categories/",
            {"name": "Old", "code": "OLD", "monthly_target_hours": 40},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["weekly_target_hours"], 9)
        self.assertEqual(res.data["monthly_target_hours"], 39)
        res = self.client.patch(
            f"/api/categories/{res.data['id']}/",
            {"monthly_target_hours": 20},
            format="json",
        )
        self.assertEqual(res.data["weekly_target_hours"], 5)

    def test_weekly_wins_over_legacy_monthly(self):
        res = self.client.post(
            "/api/categories/",
            {
                "name": "Both",
                "code": "BOTH",
                "weekly_target_hours": 7,
                "monthly_target_hours": 40,
            },
            format="json",
        )
        self.assertEqual(res.data["weekly_target_hours"], 7)

    def test_monthly_to_weekly_conversion(self):
        self.assertEqual(
            [monthly_to_weekly_hours(m) for m in (1, 10, 20, 40, 744)],
            [1, 2, 5, 9, 168],
        )


@without_festival_pass
class CategoryCompletionTests(APITestCase):
    """DONE categories: server-stamped completed_at, reversible, logs kept."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        self.dev = Category.objects.create(
            user=self.user, name="Dev", code="DEV", weekly_target_hours=8
        )
        self.lic = Category.objects.create(
            user=self.user, name="Licence", code="LIC", weekly_target_hours=4
        )
        StudyLog.objects.create(
            user=self.user,
            category=self.lic,
            date=date(2026, 10, 1),
            duration_minutes=90,
        )

    def test_new_category_is_in_progress(self):
        res = self.client.get("/api/categories/")
        self.assertTrue(all(c["completed_at"] is None for c in res.data))

    def test_mark_done_stamps_server_time_and_keeps_logs(self):
        before = timezone.now()
        res = self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.lic.refresh_from_db()
        self.assertIsNotNone(self.lic.completed_at)
        self.assertGreaterEqual(self.lic.completed_at, before)
        self.assertTrue(res.data["completed_at"].endswith("Z"))
        self.assertEqual(StudyLog.objects.filter(category=self.lic).count(), 1)

    def test_marking_done_again_keeps_original_timestamp(self):
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        self.lic.refresh_from_db()
        first = self.lic.completed_at
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        self.lic.refresh_from_db()
        self.assertEqual(self.lic.completed_at, first)

    def test_restore_clears_completed_at(self):
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        res = self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": False}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.data["completed_at"])

    def test_completed_at_cannot_be_written_directly(self):
        res = self.client.patch(
            f"/api/categories/{self.lic.id}/",
            {"completed_at": "2020-01-01T00:00:00Z"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.lic.refresh_from_db()
        self.assertIsNone(self.lic.completed_at)

    def test_last_in_progress_category_cannot_be_done(self):
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        res = self.client.patch(
            f"/api/categories/{self.dev.id}/", {"completed": True}, format="json"
        )
        self.assertEqual(res.status_code, 400)
        self.dev.refresh_from_db()
        self.assertIsNone(self.dev.completed_at)

    def test_last_in_progress_category_cannot_be_deleted(self):
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        res = self.client.delete(f"/api/categories/{self.dev.id}/")
        self.assertEqual(res.status_code, 400)
        self.assertTrue(Category.objects.filter(pk=self.dev.pk).exists())
        # A DONE category itself can still be deleted.
        res = self.client.delete(f"/api/categories/{self.lic.id}/")
        self.assertEqual(res.status_code, 204)

    def test_hub_keeps_done_hours_without_target(self):
        self.client.patch(
            f"/api/categories/{self.lic.id}/", {"completed": True}, format="json"
        )
        res = self.client.get("/api/hub/telemetry/", {"username": "operator"})
        lic = next(c for c in res.data["categories"] if c["code"] == "LIC")
        self.assertTrue(lic["is_completed"])
        self.assertIsNone(lic["weekly_target_hours"])
        self.assertEqual(res.data["summary"]["total_hours"], 1.5)

    def test_import_restores_completed_at(self):
        res = self.client.post(
            "/api/logs/import-backup/",
            {
                "categories": [
                    {
                        "code": "CERT",
                        "name": "Cert",
                        "completedAt": "2026-09-30T12:00:00Z",
                    }
                ],
                "logs": [],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        cert = Category.objects.get(user=self.user, code="CERT")
        self.assertEqual(
            cert.completed_at, datetime(2026, 9, 30, 12, 0, tzinfo=dt_timezone.utc)
        )


@without_festival_pass
class WeekStartSettingTests(APITestCase):
    """
    Weekly totals follow the calendar week (not a rolling 7 days); the first
    day of that week is a per-account setting (Monday or Sunday).
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_defaults_to_monday(self):
        res = self.client.get("/api/auth/me/")
        self.assertEqual(res.data["week_start"], "mon")

    def test_patch_week_start_persists_and_validates(self):
        res = self.client.patch("/api/auth/me/", {"week_start": " SUN "}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["week_start"], "sun")
        self.assertEqual(UserProfile.objects.get(user=self.user).week_start, "sun")
        for bad in ("tue", "", "monday"):
            res = self.client.patch("/api/auth/me/", {"week_start": bad}, format="json")
            self.assertEqual(res.status_code, 400, bad)
        self.assertEqual(UserProfile.objects.get(user=self.user).week_start, "sun")

    def test_week_start_date_helper(self):
        from .timezones import week_start_date

        wed = date(2026, 10, 21)
        self.assertEqual(week_start_date(wed, "mon"), date(2026, 10, 19))
        self.assertEqual(week_start_date(wed, "sun"), date(2026, 10, 18))
        mon = date(2026, 10, 19)
        self.assertEqual(week_start_date(mon, "mon"), mon)
        self.assertEqual(week_start_date(mon, "sun"), date(2026, 10, 18))
        sun = date(2026, 10, 25)
        self.assertEqual(week_start_date(sun, "mon"), date(2026, 10, 19))
        self.assertEqual(week_start_date(sun, "sun"), sun)

    def _hub_weekly_hours(self, today):
        with mock.patch("tracker.views.user_localdate", return_value=today):
            res = self.client.get("/api/hub/telemetry/", {"username": "operator"})
        self.assertEqual(res.status_code, 200)
        return (
            res.data["summary"]["weekly_hours"],
            res.data["categories"][0]["weekly_hours"],
        )

    def test_hub_weekly_hours_use_calendar_week(self):
        cat = Category.objects.create(
            user=self.user, name="Backend", code="BACK", weekly_target_hours=5
        )
        # Sun 10/18 (60m), Mon 10/19 (120m), Wed 10/21 (30m)
        for d, m in (
            (date(2026, 10, 18), 60),
            (date(2026, 10, 19), 120),
            (date(2026, 10, 21), 30),
        ):
            StudyLog.objects.create(
                user=self.user, category=cat, date=d, duration_minutes=m
            )

        # Monday-start week on Wed 10/21 = Mon 10/19..Sun 10/25 -> 150m
        self.assertEqual(self._hub_weekly_hours(date(2026, 10, 21)), (2.5, 2.5))
        # From Monday 00:00 the previous Sunday already belongs to last week.
        self.assertEqual(self._hub_weekly_hours(date(2026, 10, 19)), (2.5, 2.5))
        # The week before (Mon 10/12..Sun 10/18) only holds the Sunday log.
        self.assertEqual(self._hub_weekly_hours(date(2026, 10, 18)), (1.0, 1.0))

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"week_start": "sun"}
        )
        # Sunday-start week on Wed 10/21 = Sun 10/18..Sat 10/24 -> 210m
        self.assertEqual(self._hub_weekly_hours(date(2026, 10, 21)), (3.5, 3.5))
        # Next Sunday a fresh week starts.
        self.assertEqual(self._hub_weekly_hours(date(2026, 10, 25)), (0.0, 0.0))


@without_festival_pass
class UserStatusTests(APITestCase):
    """Self-declared learner-profile tags: multi-select, max 4, known ids only."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_defaults_to_empty(self):
        res = self.client.get("/api/auth/me/")
        self.assertEqual(res.data["user_statuses"], [])

    def test_patch_statuses_keeps_order_and_dedupes(self):
        res = self.client.patch(
            "/api/auth/me/",
            {"user_statuses": ["fuel_coffee", "STYLE_NIGHT_OWL", "fuel_coffee"]},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["user_statuses"], ["fuel_coffee", "style_night_owl"])
        self.assertEqual(
            UserProfile.objects.get(user=self.user).user_statuses,
            ["fuel_coffee", "style_night_owl"],
        )

    def test_rejects_more_than_max(self):
        picks = list(USER_STATUS_IDS[: MAX_USER_STATUSES + 1])
        res = self.client.patch(
            "/api/auth/me/", {"user_statuses": picks}, format="json"
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.patch(
            "/api/auth/me/", {"user_statuses": picks[:MAX_USER_STATUSES]}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data["user_statuses"]), MAX_USER_STATUSES)

    def test_rejects_unknown_ids(self):
        self.client.patch(
            "/api/auth/me/", {"user_statuses": ["arch_phoenix"]}, format="json"
        )
        res = self.client.patch(
            "/api/auth/me/",
            {"user_statuses": ["arch_phoenix", "astronaut"]},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).user_statuses, ["arch_phoenix"]
        )

    def test_retired_catalog_ids_are_hidden(self):
        # Ids removed from the catalog (e.g. the old major / hobby groups)
        # vanish from responses instead of breaking the profile.
        self.client.get("/api/auth/me/")
        UserProfile.objects.filter(user=self.user).update(
            user_statuses=["student_cs", "hobby_shogi", "style_night_owl"]
        )
        self.assertEqual(
            self.client.get("/api/auth/me/").data["user_statuses"], ["style_night_owl"]
        )

    def test_picks_saved_under_old_cap_are_trimmed(self):
        # Accounts saved when the cap was 12 show only their first picks.
        self.client.get("/api/auth/me/")
        stored = list(USER_STATUS_IDS[: MAX_USER_STATUSES + 2])
        UserProfile.objects.filter(user=self.user).update(user_statuses=stored)
        self.assertEqual(
            self.client.get("/api/auth/me/").data["user_statuses"],
            stored[:MAX_USER_STATUSES],
        )

    def test_unknown_stored_ids_are_hidden(self):
        self.client.get("/api/auth/me/")
        UserProfile.objects.filter(user=self.user).update(
            user_statuses=["retired_id", "arch_phoenix"]
        )
        self.assertEqual(
            self.client.get("/api/auth/me/").data["user_statuses"], ["arch_phoenix"]
        )

    def test_rejects_non_list(self):
        res = self.client.patch(
            "/api/auth/me/", {"user_statuses": "arch_phoenix"}, format="json"
        )
        self.assertEqual(res.status_code, 400)

    def test_accepts_ids_from_each_kind_of_group(self):
        picks = [
            "style_night_owl",
            "method_active_recall",
            "arch_phoenix",
            "fuel_coffee",
        ]
        res = self.client.patch(
            "/api/auth/me/", {"user_statuses": picks}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["user_statuses"], picks)

    @skipUnless(FRONTEND_USER_STATUS_TS.exists(), "frontend source not present")
    def test_ids_match_frontend_catalog(self):
        frontend_ids = re.findall(
            r"\['([a-z0-9_]+)', ", FRONTEND_USER_STATUS_TS.read_text(encoding="utf-8")
        )
        self.assertEqual(len(frontend_ids), len(set(frontend_ids)))
        self.assertEqual(set(frontend_ids), set(USER_STATUS_IDS))
        self.assertEqual(len(USER_STATUS_IDS), len(set(USER_STATUS_IDS)))

    def test_can_clear_statuses(self):
        self.client.patch(
            "/api/auth/me/", {"user_statuses": ["arch_phoenix"]}, format="json"
        )
        res = self.client.patch("/api/auth/me/", {"user_statuses": []}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["user_statuses"], [])


@without_festival_pass
class BitsTests(APITestCase):
    """BITS are derived from logged study: 100 per hour, stopwatch or manual."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def _bits(self):
        return self.client.get("/api/auth/me/").data["bits"]

    def test_new_account_has_no_bits(self):
        self.assertEqual(
            self._bits(),
            {"balance": 0, "earned": 0, "spent": 0, "payouts": 0, "trade": 0, "bank": 0, "per_hour": 100},
        )

    def test_existing_logs_are_paid_without_a_backfill(self):
        # Logs written before BITS existed count straight away.
        StudyLog.objects.create(user=self.user, duration_minutes=90)
        StudyLog.objects.create(user=self.user, duration_minutes=60)
        self.assertEqual(self._bits()["balance"], 250)

    def test_rounds_once_over_the_total(self):
        # Two 20-minute logs earn what one 40-minute log does (66), not 33 + 33.
        for _ in range(2):
            self.client.post(
                "/api/logs/",
                {
                    "category": None,
                    "date": "2026-10-30",
                    "duration_minutes": 20,
                    "topic": "",
                },
                format="json",
            )
        self.assertEqual(self._bits()["earned"], 66)

    def test_editing_and_deleting_logs_moves_the_balance(self):
        log = StudyLog.objects.create(user=self.user, duration_minutes=60)
        self.client.patch(
            f"/api/logs/{log.id}/", {"duration_minutes": 120}, format="json"
        )
        self.assertEqual(self._bits()["balance"], 200)
        self.client.delete(f"/api/logs/{log.id}/")
        self.assertEqual(self._bits()["balance"], 0)

    def test_only_own_logs_count(self):
        other = User.objects.create_user(username="other", password="s3cure-pass-123")
        StudyLog.objects.create(user=other, duration_minutes=600)
        self.assertEqual(self._bits()["balance"], 0)


@without_festival_pass
class BitsShopTests(APITestCase):
    """Buff shop: purchases debit BITS, an active buff pays bonus_bits onto new logs."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        # 100h logged = 10,000 BITS to spend.
        StudyLog.objects.create(user=self.user, duration_minutes=6000)

    def _buy(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _log(self, minutes):
        res = self.client.post(
            "/api/logs/",
            {
                "category": None,
                "date": "2026-10-30",
                "duration_minutes": minutes,
                "topic": "",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        return res.data

    def _balance(self):
        return self.client.get("/api/bits/").data["bits"]["balance"]

    def test_catalog_and_balance(self):
        res = self.client.get("/api/bits/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["bits"]["balance"], 10000)
        self.assertIsNone(res.data["active_buff"])
        self.assertIn("hyperdrive", [b["item_id"] for b in res.data["buffs"]])

    def test_buying_debits_the_price(self):
        res = self._buy("overclock")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["bits"]["balance"], 9400)
        self.assertEqual(res.data["bits"]["spent"], 600)
        self.assertEqual(res.data["active_buff"]["item_id"], "overclock")

    def test_rejects_unknown_item_and_short_balance(self):
        self.assertEqual(self._buy("time_machine").status_code, 400)
        StudyLog.objects.filter(user=self.user).update(duration_minutes=60)  # 100 BITS
        self.assertEqual(self._buy("overclock").status_code, 400)
        self.assertEqual(self._balance(), 100)

    def test_one_buff_at_a_time(self):
        self._buy("overclock")
        res = self._buy("focus_chip")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self._balance(), 9400)

    def test_overclock_pays_and_drains_its_minutes(self):
        self._buy("overclock")  # ×2, 600 minutes, 24h
        log = self._log(180)
        self.assertEqual(log["bonus_bits"], 300)
        self.assertEqual(log["bonus_item"], "overclock")
        for _ in range(2):
            self._log(180)
        log = self._log(180)  # only 60 of its 600 minutes are left
        self.assertEqual(log["bonus_bits"], 100)
        self.assertEqual(self._log(60)["bonus_bits"], 0)
        # 10,000 - 800 price + 1,300 base (13h) + 1,000 bonus
        self.assertEqual(self._balance(), 11700)
        # A spent buff frees the slot, but it rests before it can be bought again.
        self.assertEqual(self._buy("overclock").status_code, 400)
        later = timezone.now() + timedelta(hours=24, minutes=1)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assertEqual(self._buy("overclock").status_code, 201)

    def test_focus_chip_needs_long_sessions(self):
        self._buy("focus_chip")
        self.assertEqual(self._log(30)["bonus_bits"], 0)
        self.assertEqual(self._log(50)["bonus_bits"], 100)

    def test_night_shift_only_pays_at_night(self):
        from zoneinfo import ZoneInfo

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        tokyo = ZoneInfo("Asia/Tokyo")
        afternoon = datetime(2026, 10, 30, 15, 0, tzinfo=tokyo)
        late = datetime(2026, 10, 30, 23, 0, tzinfo=tokyo)
        with mock.patch("tracker.economy.timezone.now", return_value=afternoon):
            self._buy("night_shift")
            self.assertEqual(self._log(60)["bonus_bits"], 0)
        with mock.patch("tracker.economy.timezone.now", return_value=late):
            self.assertEqual(self._log(60)["bonus_bits"], 100)

    def test_weekend_surge_waits_for_the_weekend(self):
        from zoneinfo import ZoneInfo

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        tokyo = ZoneInfo("Asia/Tokyo")
        friday = datetime(2026, 10, 30, 12, 0, tzinfo=tokyo)
        saturday = datetime(2026, 10, 31, 12, 0, tzinfo=tokyo)
        next_monday = datetime(2026, 11, 2, 0, 30, tzinfo=tokyo)
        with mock.patch("tracker.economy.timezone.now", return_value=friday):
            self._buy("weekend_surge")
            self.assertEqual(self._log(60)["bonus_bits"], 0)
        with mock.patch("tracker.economy.timezone.now", return_value=saturday):
            self.assertEqual(self._log(60)["bonus_bits"], 50)
        with mock.patch("tracker.economy.timezone.now", return_value=next_monday):
            self.assertIsNone(self.client.get("/api/bits/").data["active_buff"])

    def test_lucky_byte_triples_on_a_hit(self):
        self._buy("lucky_byte")
        with mock.patch("tracker.economy.random.random", return_value=0.5):
            self.assertEqual(self._log(60)["bonus_bits"], 0)
        with mock.patch("tracker.economy.random.random", return_value=0.1):
            self.assertEqual(self._log(60)["bonus_bits"], 200)

    def test_warm_up_is_a_short_double(self):
        self._buy("warm_up")
        self.assertEqual(self._log(240)["bonus_bits"], 300)  # capped at 180 min per log
        self.assertEqual(self._log(240)["bonus_bits"], 200)  # 2h of its 5h left
        self.assertIsNone(self.client.get("/api/bits/").data["active_buff"])

    def test_early_bird_only_pays_in_the_morning(self):
        from zoneinfo import ZoneInfo

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        tokyo = ZoneInfo("Asia/Tokyo")
        with mock.patch(
            "tracker.economy.timezone.now",
            return_value=datetime(2026, 10, 30, 4, 30, tzinfo=tokyo),
        ):
            self._buy("early_bird")
            self.assertEqual(self._log(60)["bonus_bits"], 0)
        with mock.patch(
            "tracker.economy.timezone.now",
            return_value=datetime(2026, 10, 30, 7, 0, tzinfo=tokyo),
        ):
            self.assertEqual(self._log(60)["bonus_bits"], 200)
        with mock.patch(
            "tracker.economy.timezone.now",
            return_value=datetime(2026, 10, 30, 10, 30, tzinfo=tokyo),
        ):
            self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_deep_dive_needs_two_hour_sessions(self):
        self._buy("deep_dive")
        self.assertEqual(self._log(119)["bonus_bits"], 0)
        self.assertEqual(self._log(120)["bonus_bits"], 300)
        self.assertEqual(
            self.client.get("/api/bits/").data["active_buff"]["remaining_uses"], 3
        )

    def test_category_lock_pays_only_on_its_category(self):
        math = Category.objects.create(user=self.user, name="Math", code="MATH")
        other = Category.objects.create(user=self.user, name="Art", code="ART")
        self.assertEqual(
            self._buy("category_lock").status_code, 400
        )  # no category picked
        res = self.client.post(
            "/api/bits/buy/",
            {"item_id": "category_lock", "category": math.id},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["active_buff"]["category"]["code"], "MATH")

        def log(cat):
            return self.client.post(
                "/api/logs/",
                {
                    "category": cat.id,
                    "date": "2026-10-30",
                    "duration_minutes": 60,
                    "topic": "",
                },
                format="json",
            ).data["bonus_bits"]

        self.assertEqual(log(other), 0)
        self.assertEqual(log(math), 100)
        self.assertEqual(self._log(60)["bonus_bits"], 0)  # uncategorized

    def test_category_lock_rejects_foreign_or_done_categories(self):
        stranger = User.objects.create_user(
            username="x", email="x@example.com", password="s3cure-pass-123"
        )
        foreign = Category.objects.create(user=stranger, name="X", code="X")
        done = Category.objects.create(
            user=self.user, name="Old", code="OLD", completed_at=timezone.now()
        )
        for cat in (foreign, done):
            res = self.client.post(
                "/api/bits/buy/",
                {"item_id": "category_lock", "category": cat.id},
                format="json",
            )
            self.assertEqual(res.status_code, 400)
        self.assertEqual(self._balance(), 10000)

    def test_mystery_crate_starts_a_rolled_buff(self):
        with mock.patch("tracker.economy.random.choices", return_value=["hyperdrive"]):
            res = self._buy("mystery_crate")
        self.assertEqual(res.status_code, 201)
        buff = res.data["active_buff"]
        self.assertEqual(
            (buff["item_id"], buff["via"], buff["total_minutes"]),
            ("hyperdrive", "mystery_crate", 1500),
        )
        self.assertEqual(res.data["bits"]["spent"], 700)
        self.assertEqual(self._log(60)["bonus_bits"], 100)
        # A running crate buff holds the slot like any other.
        self.assertEqual(self._buy("warm_up").status_code, 400)

    def test_mystery_crate_odds_cover_only_runnable_buffs(self):
        from .economy import BUFFS

        offer = next(
            b
            for b in self.client.get("/api/bits/").data["buffs"]
            if b["item_id"] == "mystery_crate"
        )
        ids = {o["item_id"] for o in offer["odds"]}
        self.assertNotIn("mystery_crate", ids)
        self.assertNotIn("category_lock", ids)
        self.assertTrue(ids <= set(BUFFS))
        self.assertAlmostEqual(sum(o["chance"] for o in offer["odds"]), 1.0)

    def _cancel(self):
        return self.client.post("/api/bits/cancel/", {}, format="json")

    def test_cancelling_an_unused_buff_returns_two_thirds(self):
        self._buy("overclock")  # 800
        self.assertEqual(
            self.client.get("/api/bits/").data["active_buff"]["refund"], 400
        )
        res = self._cancel()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["refunded"], 400)
        self.assertIsNone(res.data["active_buff"])
        self.assertEqual(res.data["bits"]["spent"], 200)
        self.assertEqual(self._balance(), 10000 - 200)
        # The slot is free again.
        self.assertEqual(self._buy("focus_chip").status_code, 201)

    def test_refund_is_prorated_by_what_is_left(self):
        self._buy("overclock")  # 600 min
        self._log(180)
        self._log(120)  # 300 of 600 minutes used
        self.assertEqual(
            self._cancel().data["refunded"], 600 * 300 * 2 // (600 * 3)
        )  # 200

    def test_use_capped_buffs_refund_by_uses_left(self):
        self._buy("focus_chip")  # 800, 12 uses
        for _ in range(3):
            self._log(60)
        self.assertEqual(
            self._cancel().data["refunded"], 800 * 9 * 2 // (12 * 3)
        )  # 400

    def test_bonuses_already_paid_stay_after_cancelling(self):
        self._buy("overclock")
        log = self._log(120)
        self.assertEqual(log["bonus_bits"], 200)
        self._cancel()
        self.assertEqual(StudyLog.objects.get(pk=log["id"]).bonus_bits, 200)
        self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_crate_refund_is_based_on_the_crate_price(self):
        with mock.patch("tracker.economy.random.choices", return_value=["hyperdrive"]):
            self._buy("mystery_crate")
        self.assertEqual(self._cancel().data["refunded"], 466)

    def test_a_buff_cancelled_mid_commit_pays_nothing(self):
        # The log looked the buff up just before a cancel landed: the
        # re-check under the row lock must see it has ended.
        from .economy import active_buff, apply_buff_to_new_log

        self._buy("overclock")
        buff = active_buff(self.user)
        log = StudyLog.objects.create(user=self.user, duration_minutes=60)
        self._cancel()
        with mock.patch("tracker.economy.active_buff", return_value=buff):
            apply_buff_to_new_log(log)
        log.refresh_from_db()
        self.assertEqual(log.bonus_bits, 0)

    def test_a_used_up_buff_is_not_drawn_below_zero(self):
        from .economy import active_buff, apply_buff_to_new_log

        self._buy("focus_chip")
        buff = active_buff(self.user)
        BitPurchase.objects.filter(pk=buff.pk).update(remaining_uses=0)
        log = StudyLog.objects.create(user=self.user, duration_minutes=60)
        with mock.patch("tracker.economy.active_buff", return_value=buff):
            apply_buff_to_new_log(log)
        self.assertEqual(BitPurchase.objects.get(pk=buff.pk).remaining_uses, 0)

    def test_cancel_without_a_buff_is_rejected(self):
        self.assertEqual(self._cancel().status_code, 400)
        self._buy("overclock")
        self._cancel()
        self.assertEqual(self._cancel().status_code, 400)

    def test_hyperdrive_doubles(self):
        self._buy("hyperdrive")
        self.assertEqual(self._log(120)["bonus_bits"], 200)

    def test_buff_expires(self):
        self._buy("overclock")
        later = timezone.now() + timedelta(hours=73)
        with mock.patch("tracker.economy.timezone.now", return_value=later):
            self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_shortening_a_log_keeps_its_bonus(self):
        self._buy("overclock")
        log = self._log(120)  # +200 base, +200 bonus
        self.assertEqual(self._balance(), 9800)
        res = self.client.patch(
            f"/api/logs/{log['id']}/", {"duration_minutes": 60}, format="json"
        )
        self.assertEqual(res.data["bonus_bits"], 200)
        # Only the base rate follows the new length (-100).
        self.assertEqual(self._balance(), 9700)

    def test_deleting_a_log_takes_its_bonus_back(self):
        self._buy("overclock")
        log = self._log(120)
        self.client.delete(f"/api/logs/{log['id']}/")
        self.assertEqual(self._balance(), 9400)

    def _restore_trimmed_bonuses(self):
        migration = import_module("tracker.migrations.0025_restore_trimmed_bonuses")
        migration.restore_trimmed_bonuses(django_apps, None)

    def _mark_edited(self, log_id):
        StudyLog.objects.filter(pk=log_id).update(
            updated_at=timezone.now() + timedelta(minutes=5)
        )

    def test_migration_restores_a_trimmed_bonus(self):
        self._buy("overclock")
        log = self._log(120)
        untouched = self._log(60)
        StudyLog.objects.filter(pk=log["id"]).update(bonus_bits=100)
        self._mark_edited(log["id"])
        self._restore_trimmed_bonuses()
        self.assertEqual(StudyLog.objects.get(pk=log["id"]).bonus_bits, 200)
        self.assertEqual(StudyLog.objects.get(pk=untouched["id"]).bonus_bits, 100)
        self._restore_trimmed_bonuses()  # nothing left to restore
        self.assertEqual(StudyLog.objects.get(pk=log["id"]).bonus_bits, 200)

    def test_migration_skips_a_gap_it_cannot_pin_on_one_log(self):
        self._buy("overclock")
        first = self._log(60)
        second = self._log(60)
        StudyLog.objects.filter(pk=first["id"]).update(bonus_bits=50)
        self._mark_edited(first["id"])
        self._mark_edited(second["id"])
        self._restore_trimmed_bonuses()
        self.assertEqual(StudyLog.objects.get(pk=first["id"]).bonus_bits, 50)

    def test_migration_ignores_a_gap_with_no_edited_log(self):
        self._buy("overclock")
        kept = self._log(60)
        deleted = self._log(60)
        self.client.delete(f"/api/logs/{deleted['id']}/")
        self._restore_trimmed_bonuses()
        self.assertEqual(StudyLog.objects.get(pk=kept["id"]).bonus_bits, 100)

    def test_me_reports_spending(self):
        self._buy("overclock")
        bits = self.client.get("/api/auth/me/").data["bits"]
        self.assertEqual((bits["spent"], bits["balance"]), (600, 9400))


@without_festival_pass
class RoomTests(APITestCase):
    """MY ROOM: weekly furniture shop, inventory and layout validation."""

    def setUp(self):
        # These tests read the shop on the real date: keep any festival out of it.
        for name, value in (("active_on", None), ("is_active", False)):
            patcher = mock.patch(f"tracker.festivals.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        open_the_shop(self.user)
        StudyLog.objects.create(
            user=self.user, duration_minutes=60 * 1000
        )  # 100,000 BITS

    def _room(self):
        return self.client.get("/api/room/").data

    def _save(self, layout):
        return self.client.put("/api/room/", {"layout": layout}, format="json")

    def test_new_room_is_the_default_with_starters(self):
        room = self._room()
        self.assertEqual(room["layout"], DEFAULT_LAYOUT)
        self.assertEqual(room["inventory"]["starter_desk"], 1)
        self.assertEqual(len(room["weekly"]["items"]), 12)

    def _tokyo(self):
        from zoneinfo import ZoneInfo

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        self.user.refresh_from_db()
        return ZoneInfo("Asia/Tokyo")

    def test_lineup_is_stable_within_a_period_and_rotates(self):
        for tier, count, _ in SHOP_ROTATION:
            self.assertEqual(
                lineup_for(tier, count, 3000), lineup_for(tier, count, 3000)
            )
            self.assertNotEqual(
                lineup_for(tier, count, 3000), lineup_for(tier, count, 3001)
            )
            self.assertEqual(
                [FURNITURE[i]["tier"] for i in lineup_for(tier, count, 3000)],
                [tier] * count,
            )

    def test_a_design_comes_back_only_after_the_whole_tier_was_shown(self):
        for tier, count, _ in SHOP_ROTATION:
            designs = {art_of(i) for i in FURNITURE if FURNITURE[i]["tier"] == tier}
            per_deck = len(designs) // count
            start = 40 * per_deck  # the first period of a deck
            seen = [
                art_of(i)
                for p in range(start, start + per_deck)
                for i in lineup_for(tier, count, p)
            ]
            self.assertEqual(len(seen), len(set(seen)), tier)
            self.assertEqual(len(seen), per_deck * count)

    def test_small_turns_over_daily_medium_every_two_days_large_weekly(self):
        tokyo = self._tokyo()

        def groups(*day):
            shop = shop_lineup(self.user, datetime(*day, tzinfo=tokyo))
            return {g["tier"]: g for g in shop["groups"]}, shop

        mon, shop = groups(2026, 11, 2, 12, 0)
        self.assertEqual(len(shop["items"]), 12)
        self.assertEqual(
            sorted(FURNITURE[i]["tier"] for i in shop["items"]),
            [1] * 5 + [2] * 4 + [3] * 2 + [4],
        )
        self.assertEqual(len({art_of(i) for i in shop["items"]}), 12)
        late = groups(2026, 11, 2, 23, 59)[0]
        self.assertEqual(
            {t: g["items"] for t, g in mon.items()},
            {t: g["items"] for t, g in late.items()},
        )
        tue = groups(2026, 11, 3, 0, 1)[0]
        wed = groups(2026, 11, 4, 0, 1)[0]
        self.assertNotEqual(mon[1]["items"], tue[1]["items"])  # small: daily
        self.assertNotEqual(tue[1]["items"], wed[1]["items"])
        # Medium: two-day blocks, so exactly one of these two midnights turns it over.
        self.assertEqual(
            (mon[2]["items"] != tue[2]["items"]) + (tue[2]["items"] != wed[2]["items"]),
            1,
        )
        self.assertEqual(mon[3]["items"], wed[3]["items"])  # large and featured: weekly
        self.assertEqual(mon[4]["items"], wed[4]["items"])
        self.assertEqual(mon[1]["resets_at"], datetime(2026, 11, 3, 0, 0, tzinfo=tokyo))
        self.assertEqual(shop["resets_at"], mon[1]["resets_at"])
        self.assertEqual(mon[4]["resets_at"], datetime(2026, 11, 9, 0, 0, tzinfo=tokyo))
        nxt = groups(2026, 11, 9, 0, 1)[0]
        self.assertNotEqual(mon[4]["items"], nxt[4]["items"])

    def _reserve(self, item_id):
        return self.client.post(
            "/api/room/reserve/", {"item_id": item_id}, format="json"
        )

    def _buy_piece(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def test_a_reserved_piece_stays_buyable_after_it_rotates_out(self):
        tokyo = self._tokyo()
        with mock.patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 11, 2, 12, 0, tzinfo=tokyo),
        ):
            piece = next(g for g in self._room()["weekly"]["groups"] if g["tier"] == 1)[
                "items"
            ][0]
            res = self._reserve(piece)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data["weekly"]["reserve"], piece)
        with mock.patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 11, 5, 12, 0, tzinfo=tokyo),
        ):
            room = self._room()
            self.assertNotIn(piece, room["weekly"]["items"])
            self.assertEqual(room["weekly"]["reserve"], piece)
            self.assertEqual(self._buy_piece(piece).status_code, 201)
            self.assertIsNone(
                self._room()["weekly"]["reserve"]
            )  # bought: the hold is free again
            self.assertEqual(UserProfile.objects.get(user=self.user).shop_reserve, "")

    def test_only_one_piece_on_hold_and_only_from_the_lineup(self):
        items = self._room()["weekly"]["items"]
        self.assertEqual(self._reserve(items[0]).status_code, 200)
        self.assertEqual(
            self._reserve(items[1]).data["weekly"]["reserve"], items[1]
        )  # replaces it
        off = next(
            i for i, spec in FURNITURE.items() if spec["tier"] and i not in items
        )
        for bad in (off, "starter_desk", "no_such_piece", 7, ["x"]):
            self.assertEqual(self._reserve(bad).status_code, 400, bad)
        self.assertEqual(
            self.client.post(
                "/api/room/reserve/", [items[0]], format="json"
            ).status_code,
            400,
        )
        self.assertEqual(self._reserve(None).data["weekly"]["reserve"], None)
        self._buy_piece(items[2])
        self.assertEqual(self._reserve(items[2]).status_code, 400)  # owned already

    def test_an_unreserved_piece_cannot_be_bought_after_it_rotates_out(self):
        tokyo = self._tokyo()
        with mock.patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 11, 2, 12, 0, tzinfo=tokyo),
        ):
            piece = next(g for g in self._room()["weekly"]["groups"] if g["tier"] == 1)[
                "items"
            ][0]
        with mock.patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 11, 5, 12, 0, tzinfo=tokyo),
        ):
            self.assertEqual(self._buy_piece(piece).status_code, 400)

    def test_bits_reset_clears_the_reserve(self):
        piece = self._room()["weekly"]["items"][0]
        self._reserve(piece)
        self.client.post("/api/bits/reset/", {}, format="json")
        self.assertIsNone(self._room()["weekly"]["reserve"])

    def test_each_piece_can_be_bought_only_once(self):
        piece = self._room()["weekly"]["items"][0]
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": piece}, format="json"
            ).status_code,
            201,
        )
        res = self.client.post("/api/bits/buy/", {"item_id": piece}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self._room()["inventory"][piece], 1)

    def test_monday_and_sunday_weeks_share_a_lineup(self):
        from zoneinfo import ZoneInfo

        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        wednesday = datetime(2026, 10, 28, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
        mon_index, _ = shop_week(self.user, wednesday)
        UserProfile.objects.filter(user=self.user).update(week_start="sun")
        self.user.refresh_from_db()
        sun_index, _ = shop_week(self.user, wednesday)
        self.assertEqual(mon_index, sun_index)

    def test_buying_a_weekly_piece_adds_it_to_the_inventory(self):
        piece = self._room()["weekly"]["items"][-1]
        res = self.client.post("/api/bits/buy/", {"item_id": piece}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["bits"]["spent"], FURNITURE[piece]["price"])
        self.assertEqual(self._room()["inventory"][piece], 1)
        # Furniture never takes the buff slot.
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": "overclock"}, format="json"
            ).status_code,
            201,
        )

    def test_cannot_buy_pieces_outside_the_lineup_or_starters(self):
        weekly = self._room()["weekly"]["items"]
        off_week = next(
            i for i, spec in FURNITURE.items() if spec["tier"] and i not in weekly
        )
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": off_week}, format="json"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": "starter_desk"}, format="json"
            ).status_code,
            400,
        )

    def test_saves_a_valid_layout(self):
        layout = {
            "wall": "wall_plain",
            "floor": "floor_wood",
            "items": [
                {"id": "starter_desk", "x": 0, "y": 9},
                {"id": "starter_chair", "x": 3, "y": 10},
            ],
        }
        res = self._save(layout)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self._room()["layout"], layout)

    def test_rejects_bad_layouts(self):
        base = {"wall": "wall_plain", "floor": "floor_wood"}
        bad = [
            {**base, "items": [{"id": "plant_pot", "x": 0, "y": 10}]},  # not owned
            {
                **base,
                "items": [{"id": "starter_desk", "x": 14, "y": 9}],
            },  # off the right edge
            {
                **base,
                "items": [{"id": "starter_desk", "x": 0, "y": 2}],
            },  # floating on the wall
            {
                **base,
                "items": [
                    {"id": "starter_desk", "x": 0, "y": 9},
                    {"id": "starter_chair", "x": 2, "y": 8},
                ],
            },  # overlap, not tucked (other row)
            {
                **base,
                "items": [
                    {"id": "starter_desk", "x": 0, "y": 9},
                    {"id": "starter_desk", "x": 5, "y": 9},
                ],
            },  # one copy only
            {"wall": "wall_brick", "floor": "floor_wood", "items": []},  # unowned paint
            {**base, "items": [{"id": "starter_desk", "x": "0", "y": 9}]},  # bad type
        ]
        for layout in bad:
            self.assertEqual(self._save(layout).status_code, 400, layout)

    def test_malformed_payloads_are_rejected_not_crashing(self):
        base = {"wall": "wall_plain", "floor": "floor_wood"}
        for body in (
            [1],
            {"layout": {**base, "wall": ["x"], "items": []}},
            {"layout": {**base, "floor": {"a": 1}, "items": []}},
            {"layout": {**base, "items": [{"id": ["x"], "x": 1, "y": 9}]}},
        ):
            self.assertEqual(
                self.client.put("/api/room/", body, format="json").status_code,
                400,
                body,
            )
        for body in ([1, 2], "overclock"):
            self.assertEqual(
                self.client.post("/api/bits/buy/", body, format="json").status_code,
                400,
                body,
            )

    def test_new_endpoints_need_a_login(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get("/api/room/").status_code, 401)
        self.assertEqual(self.client.get("/api/bits/").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/bits/buy/", {"item_id": "overclock"}, format="json"
            ).status_code,
            401,
        )

    def test_clients_cannot_set_a_logs_bonus(self):
        res = self.client.post(
            "/api/logs/",
            {
                "category": None,
                "date": "2026-10-30",
                "duration_minutes": 10,
                "topic": "",
                "bonus_bits": 99999,
                "bonus_item": "x",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(StudyLog.objects.get(pk=res.data["id"]).bonus_bits, 0)

    def test_wall_pieces_must_hang_on_the_wall(self):
        BitPurchase.objects.create(user=self.user, item_id="wall_clock", price=450)
        base = {"wall": "wall_plain", "floor": "floor_wood"}
        self.assertEqual(
            self._save(
                {**base, "items": [{"id": "wall_clock", "x": 4, "y": 1}]}
            ).status_code,
            200,
        )
        self.assertEqual(
            self._save(
                {**base, "items": [{"id": "wall_clock", "x": 4, "y": 8}]}
            ).status_code,
            400,
        )

    def test_copies_from_before_the_one_each_rule_can_both_be_placed(self):
        for _ in range(2):
            BitPurchase.objects.create(user=self.user, item_id="plant_pot", price=300)
        layout = {
            "wall": "wall_plain",
            "floor": "floor_wood",
            "items": [
                {"id": "plant_pot", "x": 0, "y": 11},
                {"id": "plant_pot", "x": 15, "y": 11},
            ],
        }
        self.assertEqual(self._save(layout).status_code, 200)

    @skipUnless(FRONTEND_ROOM_ART_TS.exists(), "frontend source not present")
    def test_only_the_listed_pieces_give_off_light_each_by_kind_and_power(self):
        from .furniture import LIGHT_KINDS, LIGHTS, catalog

        for base, (kind, power, color, x, y) in LIGHTS.items():
            with self.subTest(piece=base):
                self.assertIn(base, FURNITURE)
                self.assertNotIn("base", FURNITURE[base])
                self.assertIn(kind, LIGHT_KINDS)
                self.assertIn(power, (1, 2, 3, 4))
                self.assertRegex(color, r"^#[0-9a-f]{6}$")
                self.assertTrue(0 <= x <= 1 and 0 <= y <= 3)
        rows = {row["id"]: row for row in catalog()}
        lit = {item_id for item_id, row in rows.items() if "light" in row}
        self.assertEqual(lit, {i for i, spec in FURNITURE.items() if spec.get("base", i) in LIGHTS})
        # A recoloured neon glows in its own colour.
        self.assertEqual(rows["neon_sign__emerald"]["light"]["color"], "#34d399")
        # The room's main light is the strongest; a window only a glint.
        self.assertEqual(rows["ceiling_light"]["light"]["power"], 4)
        self.assertEqual(rows["window"]["light"]["kind"], "window")
        self.assertNotIn("light", rows["bookshelf"])
        # Everything sold as a light really is one.
        for item_id, spec in FURNITURE.items():
            if spec["category"] == "lighting":
                self.assertIn(spec.get("base", item_id), LIGHTS, item_id)

    def test_the_second_wave_fills_out_a_lived_in_room(self):
        from .furniture import CHAIR_BASES, DESK_BASES, fit_of

        designs = {spec.get("base", item_id) for item_id, spec in FURNITURE.items()}
        self.assertGreaterEqual(len(designs), 880)
        for piece in ("bed_single", "sink_counter", "sofa_cord", "closet_open", "door_wood", "window_tall", "floor_jute"):
            self.assertIn(piece, designs)
        # New chairs tuck into new desks.
        self.assertIn("chair_mesh", CHAIR_BASES)
        self.assertIn("desk_simple", DESK_BASES)
        self.assertEqual(fit_of("chair_mesh__navy"), "chair")
        self.assertEqual(fit_of("cafe_table"), "desk")
        self.assertTrue((CHAIR_BASES | DESK_BASES) <= designs)

    def test_pieces_that_dont_belong_in_a_room_are_gone_and_refunded(self):
        import importlib

        cull = importlib.import_module("tracker.migrations.0036_furniture_cull")
        for gone in ("camp_campfire", "camp_tent", "cyber_food_stall", "orb_airlock_door", "dc_vault_door", "throne"):
            self.assertNotIn(gone, FURNITURE)
            self.assertIn(gone, cull.REMOVED)
        self.assertFalse(set(cull.REMOVED) & set(FURNITURE))
        # What people keep in a room stays, the ones that came with a set too.
        for kept in ("camp_backpack", "cyber_cable_mess", "hw_workbench", "intel_banker_lamp", "orb_rover_model"):
            self.assertIn(kept, FURNITURE)
        BitPurchase.objects.create(user=self.user, item_id="camp_campfire", price=4000)
        BitPurchase.objects.create(user=self.user, item_id="floor_lamp", price=3500)
        UserProfile.objects.update_or_create(user=self.user, defaults={"shop_reserve": "camp_tent"})
        from django.apps import apps as live_apps

        cull.forwards(live_apps, None)
        held = set(BitPurchase.objects.filter(user=self.user).values_list("item_id", flat=True))
        self.assertIn("floor_lamp", held)
        self.assertNotIn("camp_campfire", held)
        self.assertEqual(UserProfile.objects.get(user=self.user).shop_reserve, "")

    def test_every_piece_has_pixel_art(self):
        art_ids = []
        for path in sorted(FRONTEND_ROOM_ART_TS.parent.glob("roomArt*.ts")):
            art_ids += re.findall(
                r"^  ([a-z0-9_]+): ", path.read_text(encoding="utf-8"), re.M
            )
        self.assertEqual(len(art_ids), len(set(art_ids)), "an art id is defined twice")
        self.assertEqual(
            {spec.get("base", item_id) for item_id, spec in FURNITURE.items()},
            set(art_ids),
        )

    def test_catalog_is_sent_only_when_the_client_lacks_it(self):
        full = self.client.get("/api/room/").data
        self.assertIn("catalog", full)
        version = full["catalog_version"]
        cached = self.client.get(f"/api/room/?catalog={version}").data
        self.assertNotIn("catalog", cached)
        self.assertEqual(cached["layout"], full["layout"])
        self.assertIn("catalog", self.client.get("/api/room/?catalog=stale").data)
        saved = self.client.put(
            f"/api/room/?catalog={version}", {"layout": full["layout"]}, format="json"
        )
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn("catalog", saved.data)
        # Older clients send no version and still get the catalog back.
        legacy = self.client.put(
            "/api/room/", {"layout": full["layout"]}, format="json"
        )
        self.assertIn("catalog", legacy.data)

    def test_catalog_is_well_formed(self):
        self.assertGreaterEqual(len(FURNITURE), 1000)
        with open(
            Path(__file__).with_name("furniture_catalog.json"), encoding="utf-8"
        ) as fh:
            ids = [row["id"] for row in json.load(fh)]
        self.assertEqual(len(ids), len(set(ids)), "duplicate catalog id")
        for item_id, spec in FURNITURE.items():
            self.assertIn(
                spec["layer"], ("wall", "floor", "wall_paint", "floor_paint"), item_id
            )
            # Only what is never sold is free: starters and what study earns.
            self.assertEqual(spec["price"] == 0, spec["tier"] in (0, 6), item_id)
            if "base" in spec:
                base = FURNITURE[spec["base"]]
                self.assertEqual(
                    (spec["w"], spec["h"], spec["layer"]),
                    (base["w"], base["h"], base["layer"]),
                    item_id,
                )
                for old, new in spec["recolor"].items():
                    self.assertRegex(old, r"^#[0-9a-f]{6}$")
                    self.assertRegex(new, r"^#[0-9a-f]{6}$")


@without_festival_pass
class ProfileEmailTests(APITestCase):
    """Saving the profile must not trip over the account's own, unchanged email."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="Operator@Example.com",
            password="s3cure-pass-123",
        )
        # auth.User.email is not unique, so a legacy duplicate can exist.
        User.objects.create_user(
            username="legacy", email="operator@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)

    def test_resubmitting_own_email_succeeds_despite_duplicate(self):
        res = self.client.patch(
            "/api/auth/me/",
            {"email": "operator@example.com", "username": "operator2"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["username"], "operator2")

    def test_changing_to_taken_email_is_rejected(self):
        User.objects.create_user(
            username="other", email="other@example.com", password="s3cure-pass-123"
        )
        res = self.client.patch(
            "/api/auth/me/", {"email": "OTHER@example.com"}, format="json"
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("email", res.data)


@without_festival_pass
class ChronoThemeSyncTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_patch_chrono_theme_persists_and_validates(self):
        self.assertEqual(self.client.get("/api/auth/me/").data["chrono_theme"], "")
        res = self.client.patch(
            "/api/auth/me/", {"chrono_theme": "Nixie-Tube"}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["chrono_theme"], "nixie-tube")
        res = self.client.patch("/api/auth/me/", {"chrono_theme": "<b>"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).chrono_theme, "nixie-tube"
        )


@without_festival_pass
class UiPrefsSyncTests(APITestCase):
    """Weather widget + motion FX preferences follow the account like the Surface Theme."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_defaults_mean_never_synced(self):
        data = self.client.get("/api/auth/me/").data
        self.assertEqual(data["weather_theme"], "")
        self.assertEqual(data["weather_unit"], "")
        self.assertIsNone(data["weather_hidden"])

    def test_patch_persists_and_other_fields_untouched(self):
        self.client.patch(
            "/api/auth/me/", {"surface_theme": "code-rain"}, format="json"
        )
        res = self.client.patch(
            "/api/auth/me/",
            {
                "weather_theme": " Pixel ",
                "weather_unit": "F",
                "weather_hidden": True,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            (
                res.data["weather_theme"],
                res.data["weather_unit"],
                res.data["weather_hidden"],
            ),
            ("pixel", "f", True),
        )
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.surface_theme, "code-rain")
        # A second "device" sees the same values.
        self.assertEqual(
            self.client.get("/api/auth/me/").data["weather_theme"], "pixel"
        )

    def test_false_and_blank_values_are_saved(self):
        self.client.patch(
            "/api/auth/me/",
            {"weather_hidden": True, "weather_unit": "f"},
            format="json",
        )
        res = self.client.patch(
            "/api/auth/me/",
            {"weather_hidden": False, "weather_unit": ""},
            format="json",
        )
        self.assertEqual(
            (res.data["weather_hidden"], res.data["weather_unit"]), (False, "")
        )

    def test_validation(self):
        for payload in (
            {"weather_theme": "<b>"},
            {"weather_unit": "k"},
            {"weather_theme": "x" * 33},
        ):
            res = self.client.patch("/api/auth/me/", payload, format="json")
            self.assertEqual(res.status_code, 400, payload)

    def test_precise_location_is_not_accepted(self):
        res = self.client.patch(
            "/api/auth/me/",
            {"weather_precise": {"lat": 35.6, "lon": 139.7}},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("weather_precise", res.data)


@without_festival_pass
class FontAndAmbientPrefsSyncTests(APITestCase):
    """UI font, Ambient overlay and cursor prefs ride the same account sync as the weather widget."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)

    def test_defaults_mean_never_synced(self):
        data = self.client.get("/api/auth/me/").data
        self.assertEqual(
            (data["ui_font"], data["ambient_theme"], data["cursor_theme"]), ("", "", "")
        )
        self.assertIsNone(data["ambient_clock"])

    def test_patch_persists_normalized(self):
        res = self.client.patch(
            "/api/auth/me/",
            {
                "ui_font": " JetBrains-Mono ",
                "ambient_theme": "Rain",
                "ambient_clock": False,
                "cursor_theme": " Knight ",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            (
                res.data["ui_font"],
                res.data["ambient_theme"],
                res.data["ambient_clock"],
                res.data["cursor_theme"],
            ),
            ("jetbrains-mono", "rain", False, "knight"),
        )
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(
            (profile.ui_font, profile.ambient_theme, profile.cursor_theme),
            ("jetbrains-mono", "rain", "knight"),
        )

    def test_validation(self):
        for payload in (
            {"ui_font": "<b>"},
            {"ambient_theme": "x" * 33},
            {"ui_font": "a b"},
            {"cursor_theme": "<rook>"},
            {"cursor_theme": "x" * 33},
        ):
            res = self.client.patch("/api/auth/me/", payload, format="json")
            self.assertEqual(res.status_code, 400, payload)


@override_settings(PORTFOLIO_USERNAME="operator", PORTFOLIO_FEED_DAYS=30)
@without_festival_pass
class PortfolioFeedTests(APITestCase):
    """
    GET /api/portfolio/feed/ is a public, read-only feed for rikutomikado.tech
    limited to PORTFOLIO_USERNAME's last 30 days, excluding logs opted out via
    is_public_to_portfolio.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.category = Category.objects.create(
            user=self.user, name="Backend", code="BACK", color="#10b981"
        )
        self.public_log = StudyLog.objects.create(
            user=self.user,
            category=self.category,
            duration_minutes=90,
            topic="DRF feed",
        )
        self.private_log = StudyLog.objects.create(
            user=self.user,
            category=self.category,
            duration_minutes=30,
            topic="secret",
            is_public_to_portfolio=False,
        )

    def test_new_logs_are_public_to_portfolio_by_default(self):
        self.assertTrue(self.public_log.is_public_to_portfolio)

    def test_feed_is_anonymous_and_returns_only_flagged_logs(self):
        res = self.client.get("/api/portfolio/feed/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([log["id"] for log in res.data], [self.public_log.id])
        self.assertEqual(
            res.data[0]["category"],
            {"code": "BACK", "name": "Backend", "color": "#10b981"},
        )
        self.assertNotIn("user", res.data[0])

    def test_feed_ignores_invalid_bearer_token(self):
        res = self.client.get(
            "/api/portfolio/feed/", HTTP_AUTHORIZATION="Bearer not-a-token"
        )
        self.assertEqual(res.status_code, 200)

    def test_feed_is_read_only(self):
        res = self.client.post("/api/portfolio/feed/", {}, format="json")
        self.assertEqual(res.status_code, 405)

    def test_feed_allows_portfolio_origin(self):
        res = self.client.get(
            "/api/portfolio/feed/", HTTP_ORIGIN="https://rikutomikado.tech"
        )
        self.assertEqual(
            res["Access-Control-Allow-Origin"], "https://rikutomikado.tech"
        )

    def test_hub_flag_does_not_leak_into_portfolio_feed(self):
        self.assertTrue(self.private_log.is_public_to_hub)
        res = self.client.get("/api/portfolio/feed/")
        self.assertNotIn(self.private_log.id, [log["id"] for log in res.data])

    def test_feed_excludes_other_users_logs(self):
        other = User.objects.create_user(
            username="someone", email="someone@example.com", password="s3cure-pass-123"
        )
        other_cat = Category.objects.create(
            user=other, name="Other", code="OTHR", color="#000000"
        )
        other_log = StudyLog.objects.create(
            user=other, category=other_cat, duration_minutes=60, topic="not mine"
        )
        res = self.client.get("/api/portfolio/feed/")
        self.assertNotIn(other_log.id, [log["id"] for log in res.data])

    def test_feed_covers_only_last_30_days(self):
        today = timezone.localdate()
        edge_log = StudyLog.objects.create(
            user=self.user,
            category=self.category,
            duration_minutes=45,
            topic="29 days ago",
            date=today - timedelta(days=29),
        )
        old_log = StudyLog.objects.create(
            user=self.user,
            category=self.category,
            duration_minutes=45,
            topic="30 days ago",
            date=today - timedelta(days=30),
        )
        ids = [log["id"] for log in self.client.get("/api/portfolio/feed/").data]
        self.assertIn(edge_log.id, ids)
        self.assertNotIn(old_log.id, ids)

    @override_settings(PORTFOLIO_USERNAME="missing-user")
    def test_feed_is_empty_when_portfolio_user_missing(self):
        res = self.client.get("/api/portfolio/feed/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, [])


@without_festival_pass
class RegistrationGateTests(APITestCase):
    """POST /api/auth/register/ is closed unless ALLOW_REGISTRATION is on."""

    payload = {
        "username": "newcomer",
        "email": "newcomer@example.com",
        "password": "s3cure-pass-123",
    }

    @override_settings(ALLOW_REGISTRATION=False)
    def test_register_is_rejected_when_closed(self):
        res = self.client.post("/api/auth/register/", self.payload, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    @override_settings(ALLOW_REGISTRATION=True)
    def test_register_works_when_open(self):
        res = self.client.post("/api/auth/register/", self.payload, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(User.objects.filter(username="newcomer").exists())

    @override_settings(ALLOW_REGISTRATION=False)
    def test_existing_user_can_still_log_in_when_closed(self):
        User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        res = self.client.post(
            "/api/auth/login/",
            {"username": "operator", "password": "s3cure-pass-123"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("access", res.data)


@override_settings(PORTFOLIO_USERNAME="owner")
@without_festival_pass
class HubTelemetryAccessTests(APITestCase):
    """The public hub only ever reports the portfolio account to anonymous callers."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner", password="s3cure-pass-123"
        )
        self.other = User.objects.create_user(
            username="other", password="s3cure-pass-123"
        )
        Category.objects.create(user=self.other, name="Private Plan", code="PRIV")
        StudyLog.objects.create(
            user=self.other, date=date(2026, 10, 1), duration_minutes=120
        )

    def test_anonymous_gets_portfolio_account(self):
        res = self.client.get("/api/hub/telemetry/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["user"], "owner")

    def test_username_parameter_cannot_read_another_account(self):
        res = self.client.get("/api/hub/telemetry/", {"username": "other"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["user"], "owner")
        self.assertEqual(res.data["categories"], [])
        self.assertEqual(res.data["summary"]["total_hours"], 0)

    def test_unknown_username_looks_the_same_as_a_real_one(self):
        real = self.client.get("/api/hub/telemetry/", {"username": "other"})
        fake = self.client.get("/api/hub/telemetry/", {"username": "nobody-here"})
        self.assertEqual(set(real.data), set(fake.data))
        self.assertEqual(real.data["user"], fake.data["user"])

    def test_signed_in_user_gets_own_account(self):
        self.client.force_authenticate(user=self.other)
        res = self.client.get("/api/hub/telemetry/", {"username": "owner"})
        self.assertEqual(res.data["user"], "other")
        self.assertEqual(res.data["summary"]["total_hours"], 2.0)

    @override_settings(PORTFOLIO_USERNAME="missing-user")
    def test_missing_portfolio_account_returns_empty_payload(self):
        res = self.client.get("/api/hub/telemetry/", {"username": "other"})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("user", res.data)
        self.assertEqual(res.data["categories"], [])


@without_festival_pass
class CorsCredentialsTests(APITestCase):
    """Cross-origin requests are allowed where needed, but never with cookies."""

    def test_portfolio_origin_still_allowed(self):
        res = self.client.get(
            "/api/portfolio/feed/", HTTP_ORIGIN="https://rikutomikado.tech"
        )
        self.assertEqual(
            res["Access-Control-Allow-Origin"], "https://rikutomikado.tech"
        )
        self.assertNotIn("Access-Control-Allow-Credentials", res)

    def test_frontend_origin_preflight_allows_bearer_header(self):
        res = self.client.options(
            "/api/auth/me/",
            HTTP_ORIGIN="https://typbox.me",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="PATCH",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization, content-type",
        )
        self.assertEqual(res["Access-Control-Allow-Origin"], "https://typbox.me")
        self.assertIn("authorization", res["Access-Control-Allow-Headers"].lower())

    def test_shared_paas_origin_gets_no_credentials(self):
        res = self.client.get(
            "/api/portfolio/feed/", HTTP_ORIGIN="https://someone-else.onrender.com"
        )
        self.assertNotIn("Access-Control-Allow-Credentials", res)


@without_festival_pass
class PasswordResetConfirmThrottleTests(APITestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    def test_confirm_is_rate_limited(self):
        payload = {"uid": "bad", "token": "bad", "new_password": "s3cure-pass-123"}
        codes = [
            self.client.post(
                "/api/auth/password-reset/confirm/", payload, format="json"
            ).status_code
            for _ in range(11)
        ]
        self.assertTrue(all(code == 400 for code in codes[:10]), codes)
        self.assertEqual(codes[10], 429)


@without_festival_pass
class NewBuffTests(APITestCase):
    """STORM RUNNER, LUNAR TIDE and IRON CONTRACT, plus reset edge cases."""

    def setUp(self):
        from zoneinfo import ZoneInfo

        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        self._fixture = StudyLog.objects.create(user=self.user, duration_minutes=6000)  # 10,000 BITS
        # In the past: a log committed on the real today could fall inside a test's days.
        StudyLog.objects.filter(pk=self._fixture.pk).update(
            created_at=datetime(2020, 1, 1, tzinfo=dt_timezone.utc)
        )
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        self.tokyo = ZoneInfo("Asia/Tokyo")

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=self.tokyo)
        )

    def _buy(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _log(self, minutes, **extra):
        res = self.client.post(
            "/api/logs/",
            {
                "category": None,
                "date": "2026-11-02",
                "duration_minutes": minutes,
                "topic": "",
                **extra,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        return res.data

    def _balance(self):
        return self.client.get("/api/bits/").data["bits"]["balance"]

    # ---- STORM RUNNER
    def _reading(self, when, code=61, temp=12.0):
        return {"code": code, "temp_c": temp, "at": int(when.timestamp() * 1000)}

    def test_storm_runner_pays_only_in_rough_weather(self):
        now = datetime(2026, 11, 2, 15, 0, tzinfo=self.tokyo)
        with self._at(2026, 11, 2, 15, 0):
            self.assertEqual(self._buy("storm_runner").status_code, 201)
            self.assertEqual(self._log(60)["bonus_bits"], 0)  # no reading
            self.assertEqual(
                self._log(60, weather=self._reading(now, code=0))["bonus_bits"], 0
            )  # clear sky
            self.assertEqual(
                self._log(60, weather=self._reading(now, code=61))["bonus_bits"], 100
            )  # rain
            self.assertEqual(
                self._log(60, weather=self._reading(now, code=1, temp=-3))[
                    "bonus_bits"
                ],
                100,
            )  # frost
            stale = now - timedelta(hours=5)
            self.assertEqual(
                self._log(60, weather=self._reading(stale))["bonus_bits"], 0
            )
            for junk in (
                "rain",
                {"code": "61"},
                {"code": True, "temp_c": 1, "at": 1},
                [61],
            ):
                self.assertEqual(self._log(60, weather=junk)["bonus_bits"], 0)

    # ---- LUNAR TIDE
    def test_lunar_tide_follows_the_moon(self):
        from .economy import BUFFS, moon_light

        full = datetime(2026, 10, 26, 13, 0, tzinfo=self.tokyo)  # near full moon
        new = datetime(2026, 11, 9, 13, 0, tzinfo=self.tokyo)  # near new moon
        self.assertGreater(moon_light(full), 0.95)
        self.assertLess(moon_light(new), 0.05)
        with self._at(2026, 10, 26, 13, 0):
            self._buy("lunar_tide")
            offer = next(
                b
                for b in self.client.get("/api/bits/").data["buffs"]
                if b["item_id"] == "lunar_tide"
            )
            self.assertGreaterEqual(offer["rate_now"], 95)
            self.assertEqual(self._log(60)["bonus_bits"], round(100 * moon_light(full)))
        self.assertEqual(BUFFS["lunar_tide"]["per_hour"], 100)
        with self._at(2026, 10, 29, 13, 0):
            bonus = self._log(60)["bonus_bits"]
            self.assertLess(bonus, round(100 * moon_light(full)))

    # ---- IRON CONTRACT
    def test_iron_contract_pays_double_after_three_full_days(self):
        with self._at(2026, 11, 1, 20, 0):
            self.assertEqual(self._buy("iron_contract").status_code, 201)
            self.assertEqual(
                self._log(300)["bonus_bits"], 0
            )  # signing day doesn't count
            buff = self.client.get("/api/bits/").data["active_buff"]
            self.assertEqual(
                [d["state"] for d in buff["contract"]["days"]], ["pending"] * 3
            )
            self.assertEqual(buff["refund"], 0)
        for day in (2, 3):
            with self._at(2026, 11, day, 10, 0):
                self.assertEqual(self._log(180)["bonus_bits"], 0)
            with self._at(2026, 11, day, 21, 0):
                self.assertEqual(self._log(120)["bonus_bits"], 0)
        with self._at(2026, 11, 4, 9, 0):
            self.assertEqual(self._log(200)["bonus_bits"], 0)
            buff = self.client.get("/api/bits/").data["active_buff"]
            self.assertEqual(
                [d["state"] for d in buff["contract"]["days"]], ["done", "done", "live"]
            )
            sealed = self._log(100)
            self.assertEqual(sealed["bonus_bits"], 3000)
            self.assertEqual(sealed["bonus_item"], "iron_contract")
            self.assertIsNone(self.client.get("/api/bits/").data["active_buff"])
            # 10,000 - 1,500 stake + 3,000 payout + base for 5h + 15h
            self.assertEqual(self._balance(), 10000 - 1500 + 3000 + 2000)
            self.assertEqual(self._buy("iron_contract").status_code, 400)  # cooling down

    def test_iron_contract_missed_day_keeps_the_stake(self):
        with self._at(2026, 11, 1, 20, 0):
            self._buy("iron_contract")
        with self._at(2026, 11, 2, 12, 0):
            self._log(200)  # short of 5h
        with self._at(2026, 11, 3, 8, 0):
            self.assertIsNone(self.client.get("/api/bits/").data["active_buff"])
            self.assertEqual(self._log(400)["bonus_bits"], 0)
            self.assertEqual(self._balance(), 10000 - 1500 + 1000)
            # The slot is free again, once the cooldown is over.
            self.assertEqual(self._buy("iron_contract").status_code, 400)
        with self._at(2026, 11, 4, 8, 1):
            self.assertEqual(self._buy("iron_contract").status_code, 201)

    def test_iron_contract_cancel_refunds_nothing(self):
        with self._at(2026, 11, 1, 20, 0):
            self._buy("iron_contract")
            res = self.client.post("/api/bits/cancel/", {}, format="json")
            self.assertEqual(res.data["refunded"], 0)
            self.assertEqual(res.data["bits"]["balance"], 8500)

    def test_crate_never_rolls_the_new_buffs(self):
        from .economy import BUFFS

        for item in ("iron_contract", "storm_runner", "lunar_tide"):
            self.assertNotIn(item, BUFFS["mystery_crate"]["crate"])

    # ---- reset edge cases
    def test_buff_removed_under_a_commit_does_not_fail_the_log(self):
        from . import economy

        self._buy("overclock")
        stale = economy.active_buff(self.user)
        BitPurchase.objects.filter(
            user=self.user
        ).delete()  # a BITS reset lands in between
        with mock.patch("tracker.economy.active_buff", return_value=stale):
            log = self._log(60)
        self.assertEqual(log["bonus_bits"], 0)
        self.assertEqual(StudyLog.objects.filter(user=self.user).count(), 2)

    def test_reset_clears_bonuses_and_import_never_restores_them(self):
        self._buy("hyperdrive")
        self._log(120)
        self.assertGreater(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).count(), 0
        )
        res = self.client.post("/api/bits/reset/", {}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["bits"]["balance"], 10000 + 200)
        self.assertFalse(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists()
        )
        # A backup that carries bonuses (CSV / JSON exports do) adds hours only.
        backup = {
            "categories": [],
            "logs": [
                {
                    "date": "2026-01-01",
                    "durationMinutes": 60,
                    "createdAt": "2026-01-01T00:00:00Z",
                    "bonusBits": 99999,
                    "bonusItem": "hyperdrive",
                }
            ],
        }
        self.assertEqual(
            self.client.post(
                "/api/logs/import-backup/", backup, format="json"
            ).status_code,
            201,
        )
        self.assertEqual(self._balance(), 10000 + 200 + 100)
        self.assertFalse(
            StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists()
        )

    def test_edit_after_reset_keeps_bonus_at_zero(self):
        self._buy("hyperdrive")
        log = self._log(120)
        self.client.post("/api/bits/reset/", {}, format="json")
        res = self.client.patch(
            f"/api/logs/{log['id']}/", {"duration_minutes": 30}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["bonus_bits"], 0)
        self.client.delete(f"/api/logs/{log['id']}/")
        self.assertEqual(self._balance(), 10000)


@without_festival_pass
class StarterPackTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="operator", email="operator@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        StudyLog.objects.create(user=self.user, duration_minutes=60 * 200)  # 20,000 BITS

    def _room(self):
        return self.client.get("/api/room/").data

    def _buy(self, item_id="pack_study"):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _balance(self):
        return self.client.get("/api/bits/").data["bits"]["balance"]

    def test_every_pack_stays_in_balance(self):
        low, high = STARTER_PACK_VALUE
        for pack_id, pack in STARTER_PACKS.items():
            ids = pack_piece_ids(pack)
            tiers = [FURNITURE[i]["tier"] for i in ids]
            value = sum(FURNITURE[i]["price"] for i in ids)
            self.assertTrue(low <= value <= high, (pack_id, value))
            self.assertEqual(set(tiers), {1, 2}, pack_id)  # no large pieces, nothing limited
            self.assertLessEqual(tiers.count(2), 2, pack_id)  # a signature surface and a centrepiece at most
            self.assertTrue(8 <= len(ids) <= 12, (pack_id, len(ids)))  # the bones of a room: the shop fills it
        self.assertEqual(len(STARTER_PACKS), 3)
        self.assertEqual(STARTER_PACK_PRICE, 2500)

    def test_every_pack_can_be_set_up_as_pictured(self):
        owned = {item_id: 1 for item_id in FURNITURE}
        for pack in STARTER_PACKS.values():
            self.assertEqual(validate_layout(pack["layout"], owned), pack["layout"])

    def test_everyone_starts_with_nothing_and_a_choice(self):
        room = self._room()
        self.assertTrue(room["starter_required"])
        self.assertEqual(room["inventory"], {})
        self.assertEqual(room["layout"]["items"], [])
        self.assertEqual(len(room["starter_packs"]), len(STARTER_PACKS))
        for offer in room["starter_packs"]:
            self.assertEqual(offer["price"], STARTER_PACK_PRICE)

    def test_a_pack_costs_its_price_gives_each_piece_and_sets_up_the_room(self):
        before = self._balance()
        self.assertEqual(self._buy().status_code, 201)
        self.assertEqual(self._balance(), before - STARTER_PACK_PRICE)
        room = self._room()
        for item_id in pack_piece_ids(STARTER_PACKS["pack_study"]):
            self.assertEqual(room["inventory"][item_id], 1)
        self.assertEqual(room["inventory"]["starter_desk"], 1)  # the free basics are in now
        self.assertEqual(room["layout"], STARTER_PACKS["pack_study"]["layout"])
        self.assertFalse(room["starter_required"])

    def test_buying_one_takes_all_of_them_away(self):
        self._buy()
        self.assertEqual(self._room()["starter_packs"], [])
        before = self._balance()
        self.assertEqual(self._buy("pack_cozy").status_code, 400)
        self.assertEqual(self._balance(), before)

    def test_the_shop_is_locked_until_then(self):
        piece = self._room()["weekly"]["items"][0]
        res = self._buy(piece)
        self.assertEqual(res.status_code, 400)
        self.assertIn("starter pack", res.data["detail"])
        self.assertEqual(BitPurchase.objects.filter(user=self.user).count(), 0)
        reserve = self.client.post("/api/room/reserve/", {"item_id": piece}, format="json")
        self.assertEqual(reserve.status_code, 400)
        self._buy()
        fresh = next(
            i
            for i in self._room()["weekly"]["items"]
            if i not in pack_piece_ids(STARTER_PACKS["pack_study"]) and FURNITURE[i]["price"] <= self._balance()
        )
        self.assertEqual(self._buy(fresh).status_code, 201)

    def test_a_wish_cannot_get_round_the_lock(self):
        limited = next(i for i, s in FURNITURE.items() if s["tier"] == 5)
        event = FURNITURE[limited]["event"]
        festival = next(f for f in FESTIVAL_LIST if f["id"] == event)
        moment = datetime(2026, *festival["start"], 12, tzinfo=dt_timezone.utc)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            StudyLog.objects.create(user=self.user, duration_minutes=60, date=moment.date())
            res = self.client.post("/api/bits/starlight/", {"use": "festival", "item_id": limited}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(BitPurchase.objects.filter(user=self.user, item_id=limited).exists())

    def test_an_old_room_of_free_pieces_empties_then_the_pack_takes_over(self):
        old = {**DEFAULT_LAYOUT, "items": [{"id": "starter_desk", "x": 6, "y": 7}]}
        slot = {"name": "SPARE", "layout": old, "saved": old, "saved_at": None}
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"room_layout": old, "room_slots": [{"name": "ROOM 1", "layout": {}, "saved": None, "saved_at": None}, slot]}
        )
        room = self._room()
        self.assertEqual(room["layout"]["items"], [])
        self.assertEqual(room["rooms"][1]["layout"]["items"], [])
        self._buy()
        room = self._room()
        self.assertEqual(room["layout"], STARTER_PACKS["pack_study"]["layout"])
        self.assertEqual(room["rooms"][1]["layout"]["items"], old["items"])  # the free desk is back

    def test_an_unknown_pack_is_refused(self):
        self.assertEqual(self._buy("pack_nope").status_code, 400)
        self.assertEqual(BitPurchase.objects.filter(user=self.user).count(), 0)

    def test_the_shares_add_up_to_the_price_for_every_pack(self):
        for pack_id, pack in STARTER_PACKS.items():
            BitPurchase.objects.filter(user=self.user).delete()
            self.assertEqual(self._buy(pack_id).status_code, 201)
            rows = BitPurchase.objects.filter(user=self.user)
            self.assertEqual(sum(row.price for row in rows), STARTER_PACK_PRICE, pack_id)
            self.assertTrue(all(row.price > 0 for row in rows), pack_id)
            self.assertEqual(len(rows), len(pack_piece_ids(pack)))

    def test_a_room_cannot_be_saved_with_nothing_owned(self):
        res = self.client.put("/api/room/", {"layout": DEFAULT_LAYOUT}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_too_few_bits_buys_nothing(self):
        StudyLog.objects.filter(user=self.user).update(duration_minutes=60)
        self.assertEqual(self._buy().status_code, 400)
        self.assertEqual(BitPurchase.objects.filter(user=self.user).count(), 0)
        self.assertTrue(self._room()["starter_required"])

    def test_someone_with_furniture_gets_no_offer_and_keeps_the_basics(self):
        BitPurchase.objects.create(user=self.user, item_id="plant_pot", price=1500)
        room = self._room()
        self.assertFalse(room["starter_required"])
        self.assertEqual(room["starter_packs"], [])
        self.assertEqual(room["inventory"]["starter_desk"], 1)
        self.assertEqual(self._buy().status_code, 400)

    def test_a_reset_goes_back_to_the_empty_room(self):
        self._buy()
        self.assertEqual(self.client.post("/api/bits/reset/", {}, format="json").status_code, 200)
        room = self._room()
        self.assertTrue(room["starter_required"])
        self.assertEqual(room["layout"]["items"], [])
        self.assertEqual(self._balance(), 20000)

    def test_a_backup_remembers_it(self):
        self._buy()
        balance = self._balance()
        exported = self.client.get("/api/logs/export-economy/").data
        BitPurchase.objects.filter(user=self.user).delete()
        self.assertTrue(self._room()["starter_required"])
        data = json.loads(json.dumps(exported, default=str))
        res = self.client.post("/api/logs/import-backup/", {"logs": [], "economy": data}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertFalse(self._room()["starter_required"])
        self.assertEqual(self._balance(), balance)

    def test_a_pack_piece_gives_no_buff_cooldown(self):
        self._buy()
        self.assertEqual(self.client.get("/api/bits/").data["buff_cooldowns"], {})


class ResetDuringAFestivalTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="reveller", email="reveller@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)

    def test_a_reset_during_a_festival_keeps_the_bar_and_pays_it_once(self):
        moment = datetime(2026, 11, 4, 12, tzinfo=dt_timezone.utc)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            category = Category.objects.create(user=self.user, code="M", name="M")
            for _ in range(20):
                self.client.post(
                    "/api/logs/",
                    {"category": category.id, "date": "2026-11-04", "duration_minutes": 180, "topic": ""},
                    format="json",
                )
            before = self.client.get("/api/bits/").data
            paid = before["bits"]["payouts"]
            self.assertGreater(paid, 0)
            self.client.post("/api/bits/buy/", {"item_id": "pack_study"}, format="json")
            for _ in range(2):
                self.assertEqual(self.client.post("/api/bits/reset/", {}, format="json").status_code, 200)
                after = self.client.get("/api/bits/").data
                self.assertEqual(after["bits"]["payouts"], paid)
                self.assertEqual(after["bits"]["balance"], before["bits"]["balance"])
                self.assertEqual(after["festival"]["unlocks"], before["festival"]["unlocks"])


class DemoSnapshotTests(APITestCase):
    def test_the_demo_is_a_lived_in_account_and_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(DEBUG=True):
            path = Path(folder) / "snapshot.json"
            call_command("make_demo", out=str(path), stdout=StringIO())
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(User.objects.filter(username="aoi").exists())  # rolled back
        self.assertEqual(set(data), {"/auth/me/", "/categories/", "/logs/", "/bits/", "/bits/trade/", "/room/", "taken_on"})
        self.assertGreater(len(data["/logs/"]), 100)
        self.assertEqual(data["/logs/"][0]["date"], data["taken_on"])
        shop, room = data["/bits/"], data["/room/"]
        self.assertTrue(shop["active_buff"])
        self.assertTrue(shop["active_challenge"])
        self.assertIsNone(shop["festival"]["active"])
        self.assertFalse(room["starter_required"])
        self.assertGreater(len(room["layout"]["items"]), 8)

    def test_it_is_a_dev_only_command(self):
        with override_settings(DEBUG=False), self.assertRaises(CommandError):
            call_command("make_demo", stdout=StringIO())

    def test_the_committed_demo_needs_no_real_person(self):
        path = Path(settings.BASE_DIR).parent / "frontend" / "public" / "demo" / "snapshot.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["/auth/me/"]["email"], "demo@typbox.invalid")
        self.assertEqual(data["/auth/me/"]["username"], "aoi")


@without_festival_pass
class RoomSlotTests(APITestCase):
    """MY ROOM's five rooms: SAVE checkpoints, switching and renaming."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        open_the_shop(self.user)
        StudyLog.objects.create(user=self.user, duration_minutes=60 * 1000)

    def _rooms(self, body):
        return self.client.post("/api/room/rooms/", body, format="json")

    def _room(self):
        return self.client.get("/api/room/").data

    def _with(self, *items):
        return {
            **DEFAULT_LAYOUT,
            "items": [{"id": i, "x": x, "y": y} for i, x, y in items],
        }

    def test_five_rooms_by_default(self):
        room = self._room()
        self.assertEqual(room["active_room"], 0)
        self.assertEqual(
            [r["name"] for r in room["rooms"]], [f"ROOM {i}" for i in range(1, 6)]
        )
        self.assertTrue(all(r["saved"] is None for r in room["rooms"]))
        self.assertEqual(room["rooms"][3]["layout"], DEFAULT_LAYOUT)

    def test_save_survives_a_clear(self):
        res = self._rooms({"action": "save"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["rooms"][0]["saved"], DEFAULT_LAYOUT)
        self.assertIsNotNone(res.data["rooms"][0]["saved_at"])
        self.client.put("/api/room/", {"layout": self._with()}, format="json")  # CLEAR
        room = self._room()
        self.assertEqual(room["layout"]["items"], [])
        self.assertEqual(room["rooms"][0]["saved"], DEFAULT_LAYOUT)

    def test_switching_keeps_each_room_and_shares_the_inventory(self):
        empty = self._with()
        res = self._rooms({"action": "switch", "slot": 2, "layout": empty})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["active_room"], 2)
        # The same starter desk stands in room 3 while room 1 is parked empty.
        self.assertEqual(res.data["layout"], DEFAULT_LAYOUT)
        self.assertEqual(res.data["rooms"][0]["layout"], empty)
        desk_moved = self._with(("starter_desk", 1, 7))
        self.assertEqual(
            self.client.put(
                "/api/room/", {"layout": desk_moved}, format="json"
            ).status_code,
            200,
        )
        back = self._rooms({"action": "switch", "slot": 0})
        self.assertEqual(back.data["layout"], empty)
        self.assertEqual(back.data["rooms"][2]["layout"], desk_moved)

    def test_rename_and_validation(self):
        res = self._rooms(
            {
                "action": "rename",
                "slot": 1,
                "name": "  Focus den with a long long name  ",
            }
        )
        self.assertEqual(res.data["rooms"][1]["name"], "Focus den with a lon")
        self.assertEqual(
            self._rooms({"action": "rename", "slot": 1, "name": ""}).data["rooms"][1][
                "name"
            ],
            "ROOM 2",
        )
        for bad in (
            {"action": "switch", "slot": 5},
            {"action": "switch", "slot": True},
            {"action": "rename", "slot": 0, "name": 3},
            {"action": "fly"},
            {"action": "save", "layout": {"wall": "nope"}},
        ):
            self.assertEqual(self._rooms(bad).status_code, 400, bad)

    def test_parked_rooms_drop_pieces_no_longer_owned(self):
        piece = self._room()["weekly"]["items"]
        floor_piece = next(
            i
            for i in piece
            if FURNITURE[i]["layer"] == "floor" and FURNITURE[i]["h"] <= 3
        )
        self.client.post("/api/bits/buy/", {"item_id": floor_piece}, format="json")
        spec = FURNITURE[floor_piece]
        layout = self._with((floor_piece, 0, 11 - spec["h"] + 1))
        self.assertEqual(
            self.client.put(
                "/api/room/", {"layout": layout}, format="json"
            ).status_code,
            200,
        )
        self._rooms({"action": "save"})
        self._rooms({"action": "switch", "slot": 1})
        BitPurchase.objects.filter(user=self.user, item_id=floor_piece).delete()
        room = self._room()
        self.assertEqual(room["rooms"][0]["layout"]["items"], [])
        self.assertEqual(room["rooms"][0]["saved"]["items"], [])
        # Switching back brings in the cleaned room, which validates again.
        res = self._rooms({"action": "switch", "slot": 0})
        self.assertEqual(res.data["layout"]["items"], [])

    def test_resets_clear_every_room(self):
        self._rooms({"action": "rename", "slot": 0, "name": "Den"})
        self._rooms({"action": "save"})
        self._rooms({"action": "switch", "slot": 3})
        self.client.post("/api/bits/reset/", {}, format="json")
        room = self._room()
        self.assertEqual(room["active_room"], 0)
        self.assertEqual(room["rooms"][0]["name"], "ROOM 1")
        self.assertIsNone(room["rooms"][0]["saved"])
        self._rooms({"action": "save"})
        self.client.delete("/api/logs/clear-all/")
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual((profile.room_slots, profile.room_active_slot), ([], 0))

    def test_needs_login(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self._rooms({"action": "save"}).status_code, 401)


@without_festival_pass
class BuffReworkTests(APITestCase):
    """The November rework: each buff has its own risk; old purchases keep old rules."""

    def setUp(self):
        from zoneinfo import ZoneInfo

        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        # Well before any date these tests set the clock to, whatever today is.
        with mock.patch(
            "django.utils.timezone.now", return_value=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Tokyo"))
        ):
            StudyLog.objects.create(user=self.user, duration_minutes=60 * 100)  # 10,000 BITS
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        self.tokyo = ZoneInfo("Asia/Tokyo")

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=self.tokyo)
        )

    def _buy(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _log(self, minutes):
        res = self.client.post(
            "/api/logs/",
            {
                "category": None,
                "date": "2026-11-02",
                "duration_minutes": minutes,
                "topic": "",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        return res.data["bonus_bits"]

    def _active(self):
        return self.client.get("/api/bits/").data["active_buff"]

    def test_running_legacy_purchase_keeps_its_old_rules(self):
        from .economy import LEGACY_BUFFS

        with self._at(2026, 11, 2, 12, 0):
            self._buy("overclock")
            BitPurchase.objects.filter(user=self.user).update(
                rules=1, remaining_minutes=LEGACY_BUFFS["overclock"]["minutes"]
            )
            self.assertEqual(self._log(60), 50)  # the old ×1.5
            self.assertEqual(self._active()["total_minutes"], 1200)

    def test_new_purchases_use_the_new_rules(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("overclock")
        self.assertEqual(BitPurchase.objects.get(user=self.user).rules, 2)

    def test_overclock_lasts_one_day(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("overclock")
            self.assertEqual(self._log(60), 100)
        with self._at(2026, 11, 3, 13, 1):
            self.assertIsNone(self._active())
            self.assertEqual(self._log(60), 0)

    def test_early_bird_caps_each_morning_and_ends_on_a_missed_one(self):
        with self._at(2026, 11, 2, 20, 0):
            self._buy("early_bird")  # first morning: tomorrow
            self.assertIn("NEXT FROM 05:00", self._active()["status"])
        with self._at(2026, 11, 3, 6, 0):
            self.assertEqual(self._log(90), 300)
            self.assertEqual(
                self._log(90), 100
            )  # only 30 of the morning's 120 minutes left
            self.assertEqual(self._log(60), 0)
        with self._at(2026, 11, 4, 11, 59):  # a late commit could still save it
            self.assertIsNotNone(self._active())
        with self._at(2026, 11, 4, 12, 0):  # the 4th's morning passed with no log
            self.assertIsNone(self._active())
            self.assertEqual(self._buy("early_bird").status_code, 400)  # cooling down
        with self._at(2026, 11, 5, 12, 1):
            self.assertEqual(self._buy("early_bird").status_code, 201)

    def test_early_bird_runs_three_mornings(self):
        with self._at(2026, 11, 2, 6, 0):
            self._buy("early_bird")  # bought in the morning: today counts
            self.assertEqual(self._log(120), 400)
        with self._at(2026, 11, 3, 7, 0):
            self.assertEqual(self._log(120), 400)
        with self._at(2026, 11, 4, 8, 0):
            self.assertEqual(self._log(120), 400)
        with self._at(2026, 11, 4, 9, 30):
            self.assertIsNone(self._active())

    def test_night_shift_climbs_on_back_to_back_nights_and_resets(self):
        with self._at(2026, 11, 2, 21, 0):
            self._buy("night_shift")
        with self._at(2026, 11, 2, 23, 0):
            self.assertEqual(self._log(60), 100)
        with self._at(2026, 11, 4, 0, 30):  # the night of the 3rd (after midnight)
            self.assertEqual(self._log(60), 150)
            self.assertIn("+150", self._active()["status"])
        with self._at(2026, 11, 4, 1, 0):
            self.assertEqual(
                self._log(180), 300
            )  # 120 left of the night's 180 minutes at +150

    def test_night_shift_skipped_night_resets_the_rate(self):
        with self._at(2026, 11, 2, 21, 0):
            self._buy("night_shift")
        with self._at(2026, 11, 2, 23, 0):
            self.assertEqual(self._log(60), 100)
        with self._at(2026, 11, 4, 23, 0):  # no log on the night of the 3rd
            self.assertEqual(self._log(60), 100)

    def test_night_shift_third_night_pays_triple(self):
        with self._at(2026, 11, 2, 21, 0):
            self._buy("night_shift")
        for day, expected in ((2, 100), (3, 150), (4, 200)):
            with self._at(2026, 11, day, 23, 0):
                self.assertEqual(self._log(60), expected)

    def test_hyperdrive_shuts_down_after_a_short_day(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("hyperdrive")
            self.assertEqual(self._log(60), 100)  # the purchase day is free
            self.assertIn("FROM TOMORROW", self._active()["status"])
        with self._at(2026, 11, 3, 10, 0):
            self._log(200)
            self.assertIn("180/180", self._active()["status"])
        with self._at(2026, 11, 4, 10, 0):
            self.assertIsNotNone(self._active())  # the 3rd had 3h+
            self._log(60)  # the 4th ends short
        with self._at(2026, 11, 5, 9, 0):
            self.assertIsNone(self._active())

    def test_focus_chip_burns_out_on_a_short_log(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("focus_chip")
            self.assertEqual(self._log(50), 100)
            self.assertEqual(self._log(30), 0)  # between 25 and 50: nothing, no harm
            self.assertIsNotNone(self._active())
            self.assertEqual(self._log(20), 0)
            self.assertIsNone(self._active())

    def test_deep_dive_pays_by_length(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("deep_dive")
            self.assertEqual(self._log(100), 0)
            self.assertEqual(self._log(120), 300)
            self.assertEqual(self._log(180), 450)
            self.assertEqual(self._log(300), 700)
            self.assertEqual(self._active()["remaining_uses"], 1)

    def test_offers_show_the_best_case(self):
        offers = {b["item_id"]: b for b in self.client.get("/api/bits/").data["buffs"]}
        self.assertEqual(offers["night_shift"]["max_bonus"], 1350)
        self.assertEqual(offers["deep_dive"]["max_bonus"], 2800)
        self.assertEqual(offers["early_bird"]["max_bonus"], 1200)
        self.assertEqual(offers["early_bird"]["mornings"], 3)
        self.assertEqual(offers["warm_up"]["price"], 400)


@without_festival_pass
class TuckTests(APITestCase):
    """MY ROOM: chairs tuck into desks on the same floor row."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        open_the_shop(self.user)

    def _save(self, *items):
        layout = {
            **DEFAULT_LAYOUT,
            "items": [{"id": i, "x": x, "y": y} for i, x, y in items],
        }
        return self.client.put(
            "/api/room/", {"layout": layout}, format="json"
        ).status_code

    def test_chair_tucks_into_desk(self):
        self.assertEqual(
            self._save(("starter_desk", 4, 9), ("starter_chair", 5, 9)), 200
        )
        self.assertEqual(
            self._save(("starter_chair", 5, 9), ("starter_desk", 4, 9)), 200
        )  # either order

    def test_tucking_needs_the_same_floor_row_and_one_chair(self):
        self.assertEqual(
            self._save(("starter_desk", 4, 9), ("starter_chair", 5, 8)), 400
        )
        from .furniture import validate_layout

        owned = {
            "starter_desk": 2,
            "starter_chair": 2,
            "wall_plain": 1,
            "floor_wood": 1,
        }
        two_chairs = {
            **DEFAULT_LAYOUT,
            "items": [
                {"id": "starter_desk", "x": 4, "y": 9},
                {"id": "starter_chair", "x": 5, "y": 9},
                {"id": "starter_chair", "x": 5, "y": 9},
            ],
        }
        two_desks = {
            **DEFAULT_LAYOUT,
            "items": [
                {"id": "starter_desk", "x": 4, "y": 9},
                {"id": "starter_chair", "x": 6, "y": 9},
                {"id": "starter_desk", "x": 6, "y": 9},
            ],
        }
        from .furniture import LayoutError

        for layout in (two_chairs, two_desks):
            with self.assertRaises(LayoutError):
                validate_layout(layout, owned)

    def test_catalog_marks_fits(self):
        catalog = {r["id"]: r for r in self.client.get("/api/room/").data["catalog"]}
        self.assertEqual(catalog["starter_chair"].get("fit"), "chair")
        self.assertEqual(catalog["starter_desk"].get("fit"), "desk")
        self.assertNotIn("fit", catalog["wall_plain"])


@without_festival_pass
class ChallengeTests(APITestCase):
    """CHALLENGES: BOSS RAID and RIVAL (challenges.py)."""

    def setUp(self):
        # These tests read the shop on the real date: keep any festival out of it.
        for name, value in (("active_on", None), ("is_active", False)):
            patcher = mock.patch(f"tracker.festivals.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        from zoneinfo import ZoneInfo

        self.user = User.objects.create_user(
            username="raider", email="raider@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        # Well before any date these tests set the clock to, whatever today is.
        with mock.patch(
            "django.utils.timezone.now", return_value=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Tokyo"))
        ):
            StudyLog.objects.create(user=self.user, duration_minutes=60 * 100)  # 10,000 BITS
        UserProfile.objects.update_or_create(
            user=self.user, defaults={"timezone": "Asia/Tokyo"}
        )
        self.tokyo = ZoneInfo("Asia/Tokyo")

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=self.tokyo)
        )

    def _buy(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _log(self, minutes, category=None):
        res = self.client.post(
            "/api/logs/",
            {"category": category, "duration_minutes": minutes, "topic": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _state(self):
        return self.client.get("/api/bits/").data

    # ---- BOSS RAID
    def test_hits_crits_and_the_per_log_cap(self):
        with self._at(2026, 11, 2, 12, 0):
            res = self._buy("raid_titan")
            self.assertEqual(res.status_code, 201)
            self.assertEqual(res.data["bits"]["balance"], 10000 - 1500)
            self.assertEqual(res.data["active_challenge"]["hp"], 2400)
            self.assertEqual(self._log(60)["challenge_hit"]["damage"], 60)
            hit = self._log(120)["challenge_hit"]
            self.assertEqual((hit["hit"], hit["damage"]), ("crit", 180))
            self.assertEqual(
                self._log(400)["challenge_hit"]["damage"], 270
            )  # 180 min counted, ×1.5
            self.assertEqual(self._state()["active_challenge"]["hp"], 2400 - 510)

    def test_golem_shrugs_off_short_logs(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")
            hit = self._log(59)["challenge_hit"]
            self.assertEqual((hit["hit"], hit["damage"]), ("block", 0))
            self.assertEqual(self._log(60)["challenge_hit"]["damage"], 60)

    def test_bringing_the_boss_down_pays_the_loot(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")  # 1,200 HP, loot 1,500
            for _ in range(4):
                self.assertFalse(self._log(180)["challenge_hit"]["down"])  # 270 each
            hit = self._log(180)["challenge_hit"]
            self.assertTrue(hit["down"])
            # 1,500 loot less four counters (20 each, off the bounty; none for
            # the blow that brought it down)
            self.assertEqual(hit["payout"], 1500 - 4 * 20)
            state = self._state()
            self.assertIsNone(state["active_challenge"])
            self.assertEqual(state["last_challenge"]["outcome"], "down")
            # 10,000 - 800 entry + 15h base + the loot: the blows never touched the wallet
            self.assertEqual(state["bits"]["balance"], 10000 - 800 + 1500 + 1500 - 4 * 20)
            self.assertEqual(state["bits"]["payouts"], 1500 - 4 * 20)
            self.assertIsNone(self._log(60).get("challenge_hit"))

    def test_an_escaped_boss_keeps_the_stake_and_nothing_more(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")
            self._log(400)  # 270
            self._log(400)  # 270
            self._log(60)  # 60 → 600 of 1,200
        with self._at(2026, 11, 8, 12, 0):
            state = self._state()
            self.assertIsNone(state["active_challenge"])
            self.assertEqual(state["last_challenge"]["outcome"], "escaped")
            self.assertEqual(state["last_challenge"]["payout"], 0)
            # The stake is all it took: its blows never touched the wallet.
            self.assertEqual(state["bits"]["balance"], 10000 - 800 + int(860 * 100 / 60))

    def test_nightmare_heals_at_midnight(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_nightmare")
            self._log(120)  # 180
        with self._at(2026, 11, 3, 12, 0):
            self.assertEqual(self._state()["active_challenge"]["hp"], 1200 - 180 + 60)

    def test_warden_heals_after_a_day_with_no_log(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_warden")
            self._log(150)  # 225
        with self._at(2026, 11, 3, 23, 0):
            self.assertEqual(
                self._state()["active_challenge"]["hp"], 975
            )  # the 3rd is not over yet
        with self._at(2026, 11, 4, 10, 0):
            self.assertEqual(self._state()["active_challenge"]["hp"], 975 + 120)
            self._log(60)
        with self._at(2026, 11, 5, 10, 0):
            self.assertEqual(
                self._state()["active_challenge"]["hp"], 975 + 120 - 60
            )  # the 4th had a log

    def test_phantom_dodges(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_phantom")
            with mock.patch("tracker.challenges.random.random", return_value=0.1):
                self.assertEqual(self._log(60)["challenge_hit"]["hit"], "miss")
            with mock.patch("tracker.challenges.random.random", return_value=0.9):
                self.assertEqual(self._log(60)["challenge_hit"]["damage"], 60)

    def test_hydra_needs_categories_and_each_head_takes_its_own(self):
        with self._at(2026, 11, 2, 12, 0):
            self.assertEqual(self._buy("raid_hydra").status_code, 400)  # no categories
            cats = [
                Category.objects.create(user=self.user, name=c, code=c)
                for c in ("DEV", "MATH", "ENG", "ART")
            ]
            for minutes, cat in ((300, cats[0]), (200, cats[1]), (100, cats[2])):
                StudyLog.objects.create(
                    user=self.user, category=cat, duration_minutes=minutes
                )
            res = self._buy("raid_hydra")
            self.assertEqual(res.status_code, 201)
            heads = res.data["active_challenge"]["heads"]
            self.assertEqual([h["code"] for h in heads], ["DEV", "MATH", "ENG"])
            self.assertEqual(self._log(60, cats[0].id)["challenge_hit"]["damage"], 60)
            self.assertEqual(
                self._log(60, cats[3].id)["challenge_hit"]["hit"], "nohead"
            )
            self.assertEqual(self._log(60)["challenge_hit"]["hit"], "nohead")
            heads = self._state()["active_challenge"]["heads"]
            self.assertEqual([h["hp"] for h in heads], [340, 400, 400])

    def test_a_deleted_log_takes_its_hit_back(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")
            log = self._log(120)
            self.assertEqual(self._state()["active_challenge"]["hp"], 1020)
            self.client.patch(
                f"/api/logs/{log['id']}/", {"duration_minutes": 60}, format="json"
            )
            self.assertEqual(
                self._state()["active_challenge"]["hp"], 1140
            )  # no longer a crit
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._state()["active_challenge"]["hp"], 1200)

    def test_one_challenge_at_a_time_next_to_a_buff(self):
        with self._at(2026, 11, 2, 12, 0):
            self.assertEqual(self._buy("raid_golem").status_code, 201)
            self.assertEqual(self._buy("rival_nova").status_code, 400)
            self.assertEqual(self._buy("warm_up").status_code, 201)
            log = self._log(60)
            self.assertEqual(log["bonus_bits"], 100)  # the buff still pays
            # and hits harder: half its share of the log's BITS (x1.5 here)
            self.assertEqual(log["challenge_hit"]["damage"], 90)

    def test_forfeit_ends_it_with_nothing_back(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")
            res = self.client.post("/api/bits/challenge/forfeit/", {}, format="json")
            self.assertEqual(res.status_code, 200)
            self.assertIsNone(res.data["active_challenge"])
            self.assertEqual(res.data["last_challenge"]["outcome"], "forfeit")
            self.assertEqual(res.data["bits"]["balance"], 10000 - 800)
            self.assertEqual(
                self.client.post(
                    "/api/bits/challenge/forfeit/", {}, format="json"
                ).status_code,
                400,
            )
            self.assertEqual(self._buy("raid_golem").status_code, 201)

    def test_bits_reset_drops_challenges_and_payouts(self):
        with self._at(2026, 11, 2, 12, 0):
            self._buy("raid_golem")
            for _ in range(5):
                self._log(180)
            self.client.post("/api/bits/reset/", {}, format="json")
            state = self._state()
            self.assertEqual(state["bits"]["payouts"], 0)
            self.assertIsNone(state["last_challenge"])

    # ---- RIVAL
    def test_rival_schedule_is_fixed_per_date(self):
        from .challenges import rival_day

        day = date(2026, 11, 3)
        self.assertEqual(rival_day("orion", day), rival_day("orion", day))
        self.assertNotEqual(
            rival_day("orion", day), rival_day("orion", day + timedelta(days=1))
        )
        for start, length, _ in rival_day("nova", day):
            self.assertTrue(0 <= start < 1440 and start + length <= 1440)
        self.assertEqual(rival_day("rush", date(2026, 11, 6)), [])  # Friday: RUSH rests

    def test_winning_a_duel_pays_the_prize(self):
        from .challenges import rival_sessions

        with self._at(2026, 11, 2, 19, 0):
            self._log(600)  # before the duel: does not count
        with self._at(2026, 11, 2, 20, 0):
            res = self._buy("rival_orion")
            self.assertEqual(res.status_code, 201)
            duel = res.data["active_challenge"]
            self.assertEqual(duel["prize"], 1600)
            self.assertEqual(
                duel["starts_at"], datetime(2026, 11, 2, 20, 0, tzinfo=self.tokyo)
            )
            self.assertEqual(
                duel["ends_at"], datetime(2026, 11, 5, 20, 0, tzinfo=self.tokyo)
            )
            self.assertEqual(duel["mine"], 0)
            self.assertEqual(
                self._log(600)["challenge_hit"]["mine"], 600
            )  # counts from the moment it is bought
        for day in (3, 4):
            with self._at(2026, 11, day, 10, 0):
                self.assertEqual(self._log(600)["challenge_hit"]["kind"], "rival")
        with self._at(2026, 11, 5, 19, 59):
            duel = self._state()["active_challenge"]
            self.assertEqual(duel["mine"], 1800)
            self.assertEqual(
                [d["state"] for d in duel["days"]], ["done", "done", "live"]
            )
            start = datetime(2026, 11, 2, 20, 0, tzinfo=self.tokyo)
            end = datetime(2026, 11, 5, 19, 59, tzinfo=self.tokyo)
            theirs = sum(
                int((min(f, end) - max(b, start)).total_seconds() // 60)
                for b, f, _ in rival_sessions(self.user, "orion", start, end)
            )
            self.assertEqual(duel["theirs"], theirs)
        with self._at(2026, 11, 5, 20, 1):
            state = self._state()
            self.assertIsNone(state["active_challenge"])
            self.assertEqual(
                (state["last_challenge"]["outcome"], state["last_challenge"]["payout"]),
                ("won", 1600),
            )

    def test_losing_a_duel_pays_nothing(self):
        with self._at(2026, 11, 2, 20, 0):
            self._buy("rival_nova")
        with self._at(2026, 11, 4, 12, 0):
            duel = self._state()["active_challenge"]
            self.assertEqual(
                [d["state"] for d in duel["days"]], ["done", "live", "pending"]
            )
            self.assertGreater(duel["theirs"], 0)
        with self._at(2026, 11, 6, 0, 1):
            last = self._state()["last_challenge"]
            self.assertEqual((last["outcome"], last["payout"]), ("lost", 0))

    def test_rush_prize_follows_the_projected_hours(self):
        with self._at(
            2026, 11, 2, 12, 0
        ):  # Mon: the duel runs Tue-Thu, RUSH's light days
            light = next(
                r for r in self._state()["challenges"]["rivals"] if r["key"] == "rush"
            )
        with self._at(2026, 11, 5, 12, 0):  # Thu: Fri-Sun, the big weekend
            heavy = next(
                r for r in self._state()["challenges"]["rivals"] if r["key"] == "rush"
            )
        self.assertLess(light["prize"], heavy["prize"])
        self.assertGreater(light["prize"], light["price"])
        self.assertLessEqual(heavy["prize"], 2400)

    def test_hydra_takes_the_categories_picked(self):
        with self._at(2026, 11, 2, 12, 0):
            cats = [
                Category.objects.create(user=self.user, name=c, code=c)
                for c in ("DEV", "MATH", "ENG")
            ]
            done = Category.objects.create(
                user=self.user, name="OLD", code="OLD", completed_at=timezone.now()
            )
            other = User.objects.create_user(
                username="x", email="x@example.com", password="s3cure-pass-123"
            )
            foreign = Category.objects.create(user=other, name="F", code="F")
            buy = lambda ids: self.client.post(
                "/api/bits/buy/",
                {"item_id": "raid_hydra", "categories": ids},
                format="json",
            )
            for bad in (
                [cats[0].id],
                [cats[0].id, cats[0].id],
                [cats[0].id, done.id],
                [cats[0].id, foreign.id],
                [c.id for c in cats] + [done.id],
                "x",
            ):
                self.assertEqual(buy(bad).status_code, 400, bad)
            self.assertEqual(
                self._state()["bits"]["balance"], 10000
            )  # nothing spent on a refusal
            res = buy([cats[2].id, cats[0].id])
            self.assertEqual(res.status_code, 201)
            self.assertEqual(
                [h["code"] for h in res.data["active_challenge"]["heads"]],
                ["ENG", "DEV"],
            )
            self.assertEqual(
                [h["max"] for h in res.data["active_challenge"]["heads"]], [600, 600]
            )
            self.assertEqual(
                self._log(60, cats[1].id)["challenge_hit"]["hit"], "nohead"
            )

    def test_hydra_offer_says_how_many_heads_and_suggests_some(self):
        with self._at(2026, 11, 2, 12, 0):
            hydra = next(
                r for r in self._state()["challenges"]["raids"] if r["key"] == "hydra"
            )
            self.assertFalse(hydra["available"])
            Category.objects.create(user=self.user, name="A", code="A")
            Category.objects.create(user=self.user, name="B", code="B")
            hydra = next(
                r for r in self._state()["challenges"]["raids"] if r["key"] == "hydra"
            )
            self.assertTrue(hydra["available"])
            self.assertEqual(hydra["heads"], [2, 3])
            self.assertEqual(len(hydra["suggested"]), 2)

    def test_a_duel_bought_at_night_starts_right_away(self):
        with self._at(2026, 11, 3, 0, 20):
            self._log(30)  # before buying: not part of the duel
        with self._at(2026, 11, 3, 1, 0):
            duel = self._buy("rival_nova").data["active_challenge"]
            self.assertEqual(
                duel["starts_at"], datetime(2026, 11, 3, 1, 0, tzinfo=self.tokyo)
            )
            self.assertEqual(duel["mine"], 0)
            self.assertEqual(self._log(45)["challenge_hit"]["mine"], 45)
        with self._at(2026, 11, 6, 0, 59):
            self.assertIsNotNone(self._state()["active_challenge"])
        with self._at(2026, 11, 6, 1, 1):
            self.assertIsNone(self._state()["active_challenge"])  # 72 hours later

    def test_a_session_under_way_counts_from_the_start_of_the_duel(self):
        from .challenges import rival_day

        day = date(2026, 11, 3)
        start, length, _ = rival_day("orion", day)[0]  # the first morning session
        mid = datetime(2026, 11, 3, 0, 0, tzinfo=self.tokyo) + timedelta(
            minutes=start + 10
        )
        with mock.patch("django.utils.timezone.now", return_value=mid):
            duel = self._buy("rival_orion").data["active_challenge"]
        with mock.patch(
            "django.utils.timezone.now",
            return_value=mid + timedelta(minutes=length - 10),
        ):  # as it ends
            self.assertEqual(
                self._state()["active_challenge"]["days"][0]["theirs"], length - 10
            )

    def test_rival_sessions_never_overlap(self):
        from .challenges import RIVALS, rival_day

        for rival in RIVALS:
            for offset in range(60):
                sessions = rival_day(rival, date(2026, 11, 1) + timedelta(days=offset))
                for (s1, l1, _), (s2, _, _) in zip(sessions, sessions[1:]):
                    self.assertLess(s1 + l1, s2, (rival, offset))
                for s, l, _ in sessions:
                    self.assertLessEqual(s + l, 1440)

    def test_every_rival_can_be_bought(self):
        with self._at(2026, 11, 2, 12, 0):
            rivals = self._state()["challenges"]["rivals"]
            self.assertEqual(
                [r["key"] for r in rivals],
                ["mika", "rush", "nova", "kai", "orion", "ace"],
            )
            raids = self._state()["challenges"]["raids"]
            self.assertEqual(
                [r["key"] for r in raids],
                ["golem", "nightmare", "warden", "hydra", "phantom", "titan"],
            )
            for r in rivals:
                self.assertGreater(r["prize"], r["price"])
                self.assertGreater(r["projected"], 0)
                self.assertEqual(self._buy(r["item_id"]).status_code, 201, r["key"])
                self.client.post("/api/bits/challenge/forfeit/", {}, format="json")


@without_festival_pass
class SessionTimingAndEditTests(APITestCase):
    """A session belongs to the time it started in; edits can restore what a
    log did but never add to it."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="operator",
            email="operator@example.com",
            password="s3cure-pass-123",
        )
        self.client.force_authenticate(user=self.user)
        # Wearing ASTRA from long ago, as an account from when it came free
        # (migration 0039): the STARLIGHT tests below read its stars.
        UserProfile.objects.update_or_create(
            user=self.user,
            defaults={
                "timezone": "Asia/Tokyo",
                "charm": "astra",
                "charm_log": [{"at": "2000-01-01T00:00:00+00:00", "charm": "astra"}],
            },
        )
        self.math = Category.objects.create(user=self.user, code="MATH", name="Math")
        self.code = Category.objects.create(user=self.user, code="CODE", name="Code")
        self.spare = Category.objects.create(user=self.user, code="ART", name="Art")
        with self._at(2026, 1, 1):
            StudyLog.objects.create(user=self.user, duration_minutes=60000)

    def _at(self, month_or_year, *rest):
        parts = (month_or_year, *rest)
        moment = datetime(*parts, tzinfo=ZoneInfo("Asia/Tokyo"))
        return mock.patch("django.utils.timezone.now", return_value=moment)

    def _buy(self, item_id, **extra):
        res = self.client.post(
            "/api/bits/buy/", {"item_id": item_id, **extra}, format="json"
        )
        self.assertEqual(res.status_code, 201, res.data)

    def _log(self, minutes, category=None):
        return self.client.post(
            "/api/logs/",
            {"duration_minutes": minutes, "category": (category or self.math).id},
            format="json",
        ).data

    def _edit(self, log, minutes):
        return self.client.patch(
            f"/api/logs/{log['id']}/", {"duration_minutes": minutes}, format="json"
        ).data

    def _shop(self):
        return self.client.get("/api/bits/").data

    def _hp(self):
        return self._shop()["active_challenge"]["hp"]

    # Windows

    def test_session_past_the_morning_still_pays_and_keeps_early_bird(self):
        with self._at(2026, 3, 1, 20):
            self._buy("early_bird")
        with self._at(2026, 3, 2, 9, 1):  # studied 07:00-09:01
            self.assertEqual(self._log(121)["bonus_bits"], 400)
            self.assertIsNotNone(self._shop()["active_buff"])

    def test_session_after_the_morning_pays_nothing(self):
        with self._at(2026, 3, 1, 20):
            self._buy("early_bird")
        with self._at(2026, 3, 2, 10, 0):  # studied 09:30-10:00
            self.assertEqual(self._log(30)["bonus_bits"], 0)

    def test_session_past_two_am_stays_on_its_night_rate(self):
        with self._at(2026, 3, 2, 12):
            self._buy("night_shift")
        with self._at(2026, 3, 3, 2, 10):  # studied 23:10-02:10
            self.assertEqual(self._log(180)["bonus_bits"], 300)

    def test_session_started_before_the_purchase_does_not_reach_the_window(self):
        with self._at(2026, 3, 2, 9, 30):
            self._buy("early_bird")
        with self._at(2026, 3, 2, 10, 0):  # 150 min back is 07:30, before buying
            self.assertEqual(self._log(150)["bonus_bits"], 0)

    def test_session_past_the_last_morning_still_pays(self):
        with self._at(2026, 3, 2, 6):
            self._buy("early_bird")
            self._log(60)
        with self._at(2026, 3, 3, 6):
            self._log(60)
        with self._at(2026, 3, 4, 9, 5):  # expired at 09:00
            self.assertEqual(self._log(120)["bonus_bits"], 400)

    # Days

    def test_session_past_midnight_counts_for_the_day_it_started(self):
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 4, 0, 30):  # studied 21:30-00:30 on the 3rd
            self._log(180)
        with self._at(2026, 3, 4, 12):
            self.assertIsNotNone(self._shop()["active_buff"])

    def test_log_committed_later_in_the_morning_stays_on_that_day(self):
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 3, 12):
            self._log(180)
        with self._at(2026, 3, 4, 9):  # 10h back is yesterday, but it's past 03:00
            self._log(600)
        with self._at(2026, 3, 5, 12):
            self.assertIsNotNone(self._shop()["active_buff"])

    def test_hyperdrive_still_shuts_down_after_the_grace(self):
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 4, 2, 59):
            self.assertIsNotNone(self._shop()["active_buff"])
        with self._at(2026, 3, 4, 3, 0):
            self.assertIsNone(self._shop()["active_buff"])

    def test_contract_last_day_can_be_sealed_after_midnight(self):
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        for day in (3, 4):
            with self._at(2026, 3, day, 12):
                self._log(300)
        with self._at(2026, 3, 6, 0, 30):  # studied 19:30-00:30 on the 5th
            self.assertEqual(self._log(300)["bonus_bits"], 3000)

    # Buffs that were ended on purpose

    def test_cancelled_buff_pays_nothing_to_a_session_under_way(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self.client.post("/api/bits/cancel/", {}, format="json")
        with self._at(2026, 3, 2, 12, 30):
            self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_burnt_focus_chip_pays_nothing_to_a_session_under_way(self):
        with self._at(2026, 3, 2, 12):
            self._buy("focus_chip")
            self._log(5)
        with self._at(2026, 3, 2, 12, 30):
            self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_expired_buff_pays_only_a_session_started_before_the_expiry(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
        with self._at(2026, 3, 3, 12, 30):
            self.assertEqual(self._log(60)["bonus_bits"], 100)
        with self._at(2026, 3, 3, 12, 40):
            self.assertEqual(self._log(30)["bonus_bits"], 0)

    def test_expired_buff_is_out_of_reach_after_the_grace(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
        with self._at(2026, 3, 3, 15, 1):
            self.assertEqual(self._log(600)["bonus_bits"], 0)

    # Raid edits

    def test_fixing_a_typo_restores_the_raid_hit(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            log = self._log(120)
            self.assertEqual(self._hp(), 2220)
            self._edit(log, 12)
            self.assertEqual(self._hp(), 2388)
            self._edit(log, 120)
            self.assertEqual(self._hp(), 2220)

    def test_padding_a_log_adds_no_damage(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            log = self._log(60)
            self._edit(log, 180)
            self.assertEqual(self._hp(), 2340)

    def test_a_block_comes_back_only_as_far_as_the_commit(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            short = self._log(30)
            self._edit(short, 120)
            self.assertEqual(self._hp(), 1200)  # it bounced off when committed
            long = self._log(120)
            self._edit(long, 30)
            self.assertEqual(self._hp(), 1200)
            self._edit(long, 120)
            self.assertEqual(self._hp(), 1020)

    def test_a_restored_hit_can_bring_the_boss_down(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            before = self.client.get("/api/auth/me/").data["bits"]["earned"]
            logs = [self._log(180) for _ in range(4)]  # 270 each: 1,080
            first = logs[0]
            self._edit(first, 60)
            self.assertEqual(self._log(180)["challenge_hit"]["down"], False)
            self._edit(first, 180)
            shop = self._shop()
            self.assertIsNone(shop["active_challenge"])
            self.assertEqual(shop["last_challenge"]["outcome"], "down")
            self.assertEqual(shop["bits"]["payouts"], 1500 - 4 * 20)  # four counters off the bounty
            self.assertGreater(shop["bits"]["earned"], before)

    # Contract edits

    def test_editing_up_to_the_goal_on_the_last_day_pays_once(self):
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        for day in (3, 4):
            with self._at(2026, 3, day, 12):
                self._log(300)
        with self._at(2026, 3, 5, 12):
            log = self._log(200)
            self.assertEqual(self._edit(log, 300)["bonus_bits"], 3000)
            self.assertEqual(self._edit(log, 320)["bonus_bits"], 3000)
        self.assertEqual(
            BitPurchase.objects.get(user=self.user, item_id="iron_contract").bonus_earned,
            3000,
        )

    def test_editing_up_before_the_last_day_pays_nothing(self):
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        with self._at(2026, 3, 3, 12):
            log = self._log(200)
            self.assertEqual(self._edit(log, 300)["bonus_bits"], 0)

    def test_shortening_a_done_day_still_breaks_the_contract(self):
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        with self._at(2026, 3, 3, 12):
            log = self._log(300)
        with self._at(2026, 3, 4, 12):
            self._edit(log, 299)
            self.assertIsNone(self._shop()["active_buff"])

    # HYDRA

    def _hydra(self):
        self._buy("raid_hydra", categories=[self.math.id, self.code.id])

    def test_a_head_without_its_category_falls_with_the_first_real_kill(self):
        with self._at(2026, 3, 2, 12):
            self._hydra()
            self.assertEqual(self._hp(), 1200)
            self.client.delete(f"/api/categories/{self.code.id}/")
            self.assertEqual(self._hp(), 1200)  # nothing has been cut down yet
            for _ in range(2):
                self._log(180, self.math)
            res = self._log(60, self.math)
            self.assertTrue(res["challenge_hit"]["down"])
            self.assertEqual(self._shop()["bits"]["payouts"], 1700 - 2 * 22)  # two counters off the bounty

    def test_losing_the_last_standing_head_brings_hydra_down(self):
        with self._at(2026, 3, 2, 12):
            self._hydra()
            for _ in range(2):
                self._log(180, self.math)
            self._log(60, self.math)
            self.client.delete(f"/api/categories/{self.code.id}/")
            shop = self._shop()
            self.assertIsNone(shop["active_challenge"])
            self.assertEqual(shop["last_challenge"]["outcome"], "down")
            self.assertEqual(shop["bits"]["payouts"], 1700 - 2 * 22)

    def test_a_head_marked_done_comes_back_with_its_category(self):
        with self._at(2026, 3, 2, 12):
            self._buy(
                "raid_hydra", categories=[self.math.id, self.code.id, self.spare.id]
            )
            self._log(180, self.math)
            self._log(130, self.math)  # 270 + 130: the 400 HP head is down
            self.assertEqual(self._hp(), 800)
            self.client.patch(
                f"/api/categories/{self.code.id}/", {"completed": True}, format="json"
            )
            self.assertEqual(self._hp(), 400)
            self.client.patch(
                f"/api/categories/{self.code.id}/", {"completed": False}, format="json"
            )
            self.assertEqual(self._hp(), 800)

    def test_dropping_every_head_without_a_hit_pays_nothing(self):
        with self._at(2026, 3, 2, 12):
            self._hydra()
            self.client.delete(f"/api/categories/{self.code.id}/")
            self.client.patch(
                f"/api/categories/{self.math.id}/", {"completed": True}, format="json"
            )
            shop = self._shop()
            self.assertIsNotNone(shop["active_challenge"])
            self.assertEqual(shop["bits"]["payouts"], 0)
        with self._at(2026, 3, 8, 12):  # it got away
            shop = self._shop()
            self.assertEqual(shop["last_challenge"]["outcome"], "escaped")
            self.assertEqual(shop["bits"]["payouts"], 0)

    def test_dropping_heads_after_some_damage_still_needs_a_kill(self):
        with self._at(2026, 3, 2, 12):
            self._hydra()
            self._log(60, self.math)
            self.client.delete(f"/api/categories/{self.code.id}/")
            self.client.patch(
                f"/api/categories/{self.math.id}/", {"completed": True}, format="json"
            )
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["hp"], 1140)
            self.assertEqual(shop["bits"]["payouts"], 0)

    # Log lock

    def test_a_log_locks_three_days_after_its_commit(self):
        with self._at(2026, 3, 2, 12):
            log = self._log(60)
            self.assertIn("editable_until", log)
        with self._at(2026, 3, 5, 11, 59):
            self.assertEqual(self._edit(log, 50)["duration_minutes"], 50)
        with self._at(2026, 3, 5, 12):
            res = self.client.patch(
                f"/api/logs/{log['id']}/", {"duration_minutes": 40}, format="json"
            )
            self.assertEqual(res.status_code, 403)
            res = self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(res.status_code, 403)
        saved = StudyLog.objects.get(pk=log["id"])
        self.assertEqual(saved.duration_minutes, 50)

    def test_a_locked_log_goes_with_a_full_reset(self):
        with self._at(2026, 3, 2, 12):
            self._log(60)
        with self._at(2026, 4, 1):
            res = self.client.delete("/api/logs/clear-all/")
            self.assertEqual(res.status_code, 200)
        self.assertFalse(StudyLog.objects.filter(user=self.user).exists())

    # Deleting returns the draw

    def _buff(self, item_id):
        return BitPurchase.objects.get(user=self.user, item_id=item_id)

    def test_deleting_returns_minutes_and_recommitting_pays_the_same(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
            self.assertEqual(self._buff("overclock").remaining_minutes, 480)
            self.client.delete(f"/api/logs/{log['id']}/")
            buff = self._buff("overclock")
            self.assertEqual((buff.remaining_minutes, buff.bonus_earned), (600, 0))
            self.assertEqual(self._log(120)["bonus_bits"], 200)
            self.assertEqual(self._buff("overclock").remaining_minutes, 480)

    def test_deleting_returns_a_use(self):
        with self._at(2026, 3, 2, 12):
            self._buy("focus_chip")
            log = self._log(60)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._buff("focus_chip").remaining_uses, 12)

    def test_deleting_reopens_a_used_up_buff(self):
        with self._at(2026, 3, 2, 12):
            self._buy("warm_up")
            log = self._log(180)
            self._log(120)
            self.assertIsNone(self._shop()["active_buff"])
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._buff("warm_up").remaining_minutes, 180)
            self.assertIsNotNone(self._shop()["active_buff"])

    def test_deleting_frees_the_morning_cap(self):
        with self._at(2026, 3, 2, 6):
            self._buy("early_bird")
            log = self._log(120)
            self.assertEqual(self._log(60)["bonus_bits"], 0)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._log(60)["bonus_bits"], 200)

    def test_deleting_the_only_log_of_a_night_drops_the_climb(self):
        with self._at(2026, 3, 2, 22):
            self._buy("night_shift")
            first = self._log(60)
            self.client.delete(f"/api/logs/{first['id']}/")
        with self._at(2026, 3, 3, 22):
            self.assertEqual(self._log(60)["bonus_bits"], 100)

    def test_a_lucky_byte_roll_stays_spent(self):
        with self._at(2026, 3, 2, 12):
            self._buy("lucky_byte")
            log = self._log(60)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._buff("lucky_byte").remaining_uses, 19)

    def test_deleting_after_a_cancel_returns_nothing(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
            refund = self.client.post("/api/bits/cancel/", {}, format="json").data["refunded"]
            self.client.delete(f"/api/logs/{log['id']}/")
            buff = self._buff("overclock")
            self.assertEqual((buff.remaining_minutes, buff.refunded), (480, refund))
            self.assertIsNone(self._shop()["active_buff"])

    def test_deleting_after_another_buff_started_does_not_revive_the_old_one(self):
        with self._at(2026, 3, 2, 12):
            self._buy("warm_up")
            log = self._log(180)
            self._log(120)
        with self._at(2026, 3, 3, 12, 5):
            self._buy("overclock")
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._buff("warm_up").remaining_minutes, 0)
            self.assertEqual(self._shop()["active_buff"]["item_id"], "overclock")

    def test_a_burnt_focus_chip_stays_burnt_after_deleting_the_short_log(self):
        with self._at(2026, 3, 2, 12):
            self._buy("focus_chip")
            log = self._log(5)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertIsNone(self._shop()["active_buff"])

    def test_a_log_from_before_draws_were_recorded_deletes_cleanly(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
            BitPurchase.objects.filter(item_id="overclock").update(state={})
            res = self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(res.status_code, 204)
            self.assertEqual(self._buff("overclock").remaining_minutes, 480)

    def test_another_users_log_never_touches_my_buff(self):
        other = User.objects.create_user(
            username="other", email="other@example.com", password="s3cure-pass-123"
        )
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
            self.client.force_authenticate(user=other)
            res = self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(res.status_code, 404)
            self.client.force_authenticate(user=self.user)
            self.assertEqual(self._buff("overclock").remaining_minutes, 480)

    # A log whose buff is over

    def test_editing_a_log_after_its_buff_ended_keeps_the_bonus(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
        with self._at(2026, 3, 3, 16):  # expired at 12:00, past the grace
            balance = self._shop()["bits"]["balance"]
            self.assertEqual(self._edit(log, 60)["bonus_bits"], 200)
            self.assertEqual(self._edit(log, 240)["bonus_bits"], 200)
            self.assertEqual(self._shop()["bits"]["balance"], balance + 200)
            self.assertIsNone(self._shop()["active_buff"])

    def test_deleting_a_log_after_its_buff_ended_takes_the_bonus_only(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            log = self._log(120)
        with self._at(2026, 3, 3, 16):
            balance = self._shop()["bits"]["balance"]
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._shop()["bits"]["balance"], balance - 400)
            self.assertIsNone(self._shop()["active_buff"])
            self.assertEqual(self._log(60)["bonus_bits"], 0)

    def test_editing_a_log_after_its_raid_settled_changes_nothing(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            logs = [self._log(180) for _ in range(5)]
            self.assertEqual(self._shop()["bits"]["payouts"], 1500 - 4 * 20)
            self._edit(logs[0], 30)
            self.client.delete(f"/api/logs/{logs[1]['id']}/")
            self.assertEqual(self._shop()["bits"]["payouts"], 1500 - 4 * 20)

    # Buff cooldown

    def _cooldown(self):
        return self._shop()["buff_cooldowns"] or None

    def _buy_status(self, item_id):
        return self.client.post(
            "/api/bits/buy/", {"item_id": item_id}, format="json"
        ).status_code

    def test_a_buff_that_ran_out_of_time_starts_the_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self._log(10)
        with self._at(2026, 3, 3, 12, 1):
            self.assertIsNotNone(self._cooldown())
            self.assertEqual(self._buy_status("overclock"), 400)
        with self._at(2026, 3, 4, 12, 0):
            self.assertIsNone(self._cooldown())
            self.assertEqual(self._buy_status("overclock"), 201)

    def test_a_used_up_buff_cools_down_from_when_it_ran_out(self):
        with self._at(2026, 3, 2, 12):
            self._buy("warm_up")
            self._log(180)
            self._log(120)
            self.assertIsNone(self._shop()["active_buff"])
            self.assertEqual(self._buy_status("warm_up"), 400)
        with self._at(2026, 3, 3, 12):
            self.assertEqual(self._buy_status("warm_up"), 201)

    def test_deleting_the_last_log_of_a_used_up_buff_lifts_its_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("warm_up")
            self._log(180)
            last = self._log(120)
            self.assertIsNotNone(self._cooldown())
            self.client.delete(f"/api/logs/{last['id']}/")
            self.assertIsNone(self._cooldown())
            self.assertIsNotNone(self._shop()["active_buff"])

    def test_cancelling_a_used_buff_starts_the_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self._log(60)
            self.client.post("/api/bits/cancel/", {}, format="json")
            self.assertEqual(self._buy_status("overclock"), 400)

    def test_cancelling_an_unused_buff_leaves_no_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self.client.post("/api/bits/cancel/", {}, format="json")
            self.assertIsNone(self._cooldown())
            self.assertEqual(self._buy_status("warm_up"), 201)

    def test_challenges_and_furniture_ignore_the_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self._log(60)
            self.client.post("/api/bits/cancel/", {}, format="json")
            self.assertEqual(self._buy_status("raid_golem"), 201)

    def test_a_reset_clears_the_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self._log(60)
            self.client.post("/api/bits/cancel/", {}, format="json")
            self.client.post("/api/bits/reset/", {}, format="json")
            self.assertIsNone(self._cooldown())

    # STARLIGHT, worked out from the logs

    def _starlight(self):
        return self._shop()["starlight"]

    def _stars(self):
        return self._starlight()["stars"]

    def _set_stars(self, n):
        """A clean slate holding `n` stars: the fixture's log stops counting."""
        StudyLog.objects.filter(user=self.user).update(bonus_item="overclock")
        UserProfile.objects.filter(user=self.user).update(star_spends=[])
        for i in range(n):
            day = date(2025, 1, 1) + timedelta(days=i)
            log = StudyLog.objects.create(user=self.user, duration_minutes=1, date=day)
            StudyLog.objects.filter(pk=log.pk).update(
                created_at=datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo("Asia/Tokyo"))
            )

    def test_old_logs_light_stars_up_to_the_cap(self):
        self._set_stars(20)
        with self._at(2026, 3, 2, 12):
            starlight = self._starlight()
            self.assertEqual(starlight["stars"], 14)
            self.assertEqual(len(starlight["days"]), 20)

    def test_one_star_a_day(self):
        self._set_stars(0)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._log(30)["star_lit"][0]["stars"], 1)
            self.assertNotIn("star_lit", self._log(30))
            self.assertEqual(self._stars(), 1)
        with self._at(2026, 3, 3, 12):
            self.assertEqual(self._log(30)["star_lit"][0]["stars"], 2)

    def test_a_log_a_buff_paid_on_lights_no_astra_star(self):
        self._set_stars(0)
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            # Charms that count buffed days (AURORA) or minutes (NEBULA) are
            # marked on it; ASTRA isn't among them.
            lit = [s["charm"] for s in self._log(30).get("star_lit") or []]
            self.assertNotIn("astra", lit)
            self.assertEqual(self._stars(), 0)

    def test_deleting_the_only_log_of_a_day_takes_its_star(self):
        self._set_stars(0)
        with self._at(2026, 3, 2, 12):
            log = self._log(30)
            self.assertEqual(self._stars(), 1)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._stars(), 0)

    def test_spending_counts_only_the_stars_after_it(self):
        self._set_stars(14)
        with self._at(2026, 3, 2, 12):
            self.client.post("/api/bits/starlight/", {"use": "reroll"}, format="json")
            self.assertEqual(self._stars(), 12)
            self._log(30)  # today's star lands before today's spend
            self.assertEqual(self._stars(), 12)
        with self._at(2026, 3, 3, 12):
            self._log(30)
            self.assertEqual(self._stars(), 13)

    def test_a_clear_empties_it_and_an_import_counts_again(self):
        self._set_stars(0)
        logs = [
            {"date": f"2026-02-{d:02d}", "duration_minutes": 60, "createdAt": f"2026-02-{d:02d}T03:00:00Z"}
            for d in range(1, 11)
        ]
        with self._at(2026, 3, 2, 12):
            self._log(30)
            self.client.post("/api/bits/starlight/", {"use": "reroll"}, format="json")
            self.client.delete("/api/logs/clear-all/")
            self.assertEqual(self._starlight()["stars"], 0)
            self.assertEqual(self._starlight()["days"], [])
            res = self.client.post(
                "/api/logs/import-backup/", {"categories": [], "logs": logs}, format="json"
            )
            self.assertEqual(res.status_code, 201)
            self.assertEqual(self._stars(), 10)

    def test_a_bits_reset_forgets_what_was_spent(self):
        self._set_stars(5)
        with self._at(2026, 3, 2, 12):
            self.client.post("/api/bits/starlight/", {"use": "reroll"}, format="json")
            self.assertEqual(self._stars(), 3)
            self.client.post("/api/bits/reset/", {}, format="json")
            self.assertEqual(self._stars(), 6)  # the fixture's log lights too

    def test_a_future_dated_log_lights_nothing(self):
        self._set_stars(0)
        with self._at(2026, 3, 2, 12):
            res = self.client.post(
                "/api/logs/",
                {"duration_minutes": 30, "category": self.math.id, "date": "2026-03-20"},
                format="json",
            ).data
            self.assertNotIn("star_lit", res)
            self.assertEqual(self._stars(), 0)

    # STARLIGHT saves a buff

    def test_starlight_saves_hyperdrive_once_for_seven_stars(self):
        self._set_stars(9)
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 4, 3, 0):  # the 3rd had no log
            shop = self._shop()
            self.assertIsNotNone(shop["active_buff"])
            self.assertTrue(shop["active_buff"]["guarded"])
            self.assertEqual(shop["starlight"]["stars"], 2)
            self.assertEqual(shop["starlight"]["last_guard"]["name"], "HYPERDRIVE")
            self._log(180)
        with self._at(2026, 3, 6, 3, 0):  # the 5th empty: no second save
            self.assertIsNone(self._shop()["active_buff"])

    def test_too_few_stars_save_nothing(self):
        self._set_stars(6)
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 4, 3, 0):
            shop = self._shop()
            self.assertIsNone(shop["active_buff"])
            self.assertEqual(shop["starlight"]["stars"], 6)

    def test_two_failures_at_once_spend_no_stars(self):
        self._set_stars(14)
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 5, 3, 0):
            shop = self._shop()
            self.assertIsNone(shop["active_buff"])
            self.assertEqual(shop["starlight"]["stars"], 14)

    def test_a_second_request_finds_the_failure_already_covered(self):
        from .economy import _rescue_or_close, active_buff

        self._set_stars(14)
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 4, 3, 0):
            stale = BitPurchase.objects.select_related("user").get(
                user=self.user, item_id="hyperdrive"
            )
            self.assertIsNotNone(active_buff(self.user))
            self.assertEqual(self._stars(), 7)
            self.assertTrue(_rescue_or_close(stale, timezone.now()))
            self.assertEqual(self._stars(), 7)

    def test_starlight_saves_a_contract_day_and_it_still_pays(self):
        self._set_stars(7)
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        with self._at(2026, 3, 4, 3, 0):
            buff = self._shop()["active_buff"]
            self.assertEqual(buff["contract"]["days"][0]["state"], "done")
            self.assertTrue(buff["contract"]["days"][0]["covered"])
        with self._at(2026, 3, 4, 12):
            self._log(300)
        with self._at(2026, 3, 5, 12):
            self.assertEqual(self._log(300)["bonus_bits"], 3000)

    def test_starlight_cannot_save_the_last_day_of_a_contract(self):
        self._set_stars(7)
        with self._at(2026, 3, 2, 10):
            self._buy("iron_contract")
        for day in (3, 4):
            with self._at(2026, 3, day, 12):
                self._log(300)
        with self._at(2026, 3, 6, 3, 0):
            self.assertIsNone(self._shop()["active_buff"])

    def test_starlight_saves_early_bird_from_a_missed_morning(self):
        self._set_stars(7)
        with self._at(2026, 3, 1, 20):
            self._buy("early_bird")
        with self._at(2026, 3, 2, 12, 0):
            self.assertIsNotNone(self._shop()["active_buff"])
            self.assertEqual(self._stars(), 0)
        with self._at(2026, 3, 3, 7):
            self.assertEqual(self._log(60)["bonus_bits"], 200)

    def test_starlight_saves_focus_chip_from_a_short_log(self):
        self._set_stars(14)
        with self._at(2026, 3, 2, 12):
            self._buy("focus_chip")
            self.assertEqual(self._log(5)["bonus_bits"], 0)
            shop = self._shop()
            self.assertIsNotNone(shop["active_buff"])
            self.assertEqual(shop["starlight"]["stars"], 7)
            self._log(5)  # the one save is gone
            self.assertIsNone(self._shop()["active_buff"])

    def test_a_buff_with_no_condition_shows_no_guard(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self.assertFalse(self._shop()["active_buff"]["guardable"])

    # STARLIGHT wishes

    def _wish(self, use):
        return self.client.post("/api/bits/starlight/", {"use": use}, format="json")

    def test_a_reroll_deals_the_shop_again_for_two_stars(self):
        from .furniture import shop_lineup

        self._set_stars(2)
        with self._at(2026, 3, 2, 12):
            before = shop_lineup(self.user)["items"]
            self.assertEqual(self._wish("reroll").status_code, 200)
            self.assertNotEqual(shop_lineup(self.user)["items"], before)
            self.assertEqual(self._stars(), 0)
            self.assertEqual(self._wish("reroll").status_code, 400)

    def test_an_omen_tells_what_the_next_crate_holds(self):
        from .economy import BUFFS

        self._set_stars(6)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._wish("omen").status_code, 200)
            told = self._starlight()["omen"]
            self.assertIsNotNone(told)
            self.assertEqual(self._wish("omen").status_code, 400)
            self.assertEqual(self._stars(), 3)  # refused without taking stars
            self._buy("mystery_crate")
            self.assertEqual(self._shop()["active_buff"]["name"], told)
            self.assertIsNone(self._starlight()["omen"])
            self.assertIn(self._shop()["active_buff"]["item_id"], BUFFS)

    def test_an_omen_is_gone_when_the_crate_changes(self):
        self._set_stars(9)
        with self._at(2026, 3, 2, 11, 59):
            self.assertEqual(self._wish("omen").status_code, 200)
            star = self._starlight()
            self.assertIsNotNone(star["omen"])
            self.assertEqual(star["crate_turns_at"].astimezone(ZoneInfo("Asia/Tokyo")).hour, 12)
        with self._at(2026, 3, 2, 12, 0):
            star = self._starlight()
            self.assertIsNone(star["omen"])
            self.assertEqual(star["crate_turns_at"].astimezone(ZoneInfo("Asia/Tokyo")).hour, 18)
            self.assertEqual(self._wish("omen").status_code, 200)  # a new crate to read
            self.assertIsNotNone(self._starlight()["omen"])

    def test_an_old_omen_does_not_decide_the_new_crate(self):
        self._set_stars(6)
        with self._at(2026, 3, 2, 11), mock.patch("tracker.economy.roll_crate", return_value="warm_up"):
            self._wish("omen")
        with self._at(2026, 3, 2, 12), mock.patch("tracker.economy.roll_crate", return_value="overclock"):
            self._buy("mystery_crate")
            self.assertEqual(self._shop()["active_buff"]["item_id"], "overclock")

    def test_the_last_turn_of_the_day_ends_at_midnight(self):
        self._set_stars(6)
        with self._at(2026, 3, 2, 23, 30):
            self.assertEqual(
                self._starlight()["crate_turns_at"].astimezone(ZoneInfo("Asia/Tokyo")),
                datetime(2026, 3, 3, 0, 0, tzinfo=ZoneInfo("Asia/Tokyo")),
            )

    def test_no_omen_for_a_crate_that_rests_past_the_change(self):
        self._set_stars(6)
        with self._at(2026, 3, 2, 12):
            BitPurchase.objects.create(
                user=self.user, item_id="warm_up", via="mystery_crate", price=700,
                expires_at=timezone.now() - timedelta(hours=1),
            )
            self.assertTrue(self._starlight()["omen_too_late"])
            self.assertEqual(self._wish("omen").status_code, 400)
            self.assertEqual(self._stars(), 6)

    def test_an_unknown_or_refused_wish_takes_no_stars(self):
        self._set_stars(1)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._wish("everything").status_code, 400)
            self.assertEqual(self._wish("omen").status_code, 400)
            self.assertEqual(self._stars(), 1)
            self.assertEqual(self._starlight()["omen"], None)

    # Imports and buffs

    def test_an_imported_old_log_stays_sealed_and_a_new_one_is_open(self):
        with self._at(2026, 3, 10, 12):
            res = self.client.post(
                "/api/logs/import-backup/",
                {
                    "categories": [],
                    "logs": [
                        {"date": "2026-03-01", "duration_minutes": 61, "createdAt": "2026-03-01T03:00:00Z"},
                        {"date": "2026-03-09", "duration_minutes": 31, "createdAt": "2026-03-09T03:00:00Z"},
                    ],
                },
                format="json",
            )
            self.assertEqual(res.status_code, 201)
            old = StudyLog.objects.get(user=self.user, duration_minutes=61)
            recent = StudyLog.objects.get(user=self.user, duration_minutes=31)
            self.assertEqual(self.client.delete(f"/api/logs/{old.id}/").status_code, 403)
            self.assertEqual(self.client.delete(f"/api/logs/{recent.id}/").status_code, 204)

    def test_an_import_neither_pays_a_running_buff_nor_starts_a_cooldown(self):
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self.client.post(
                "/api/logs/import-backup/",
                {"categories": [], "logs": [{"date": "2026-03-01", "duration_minutes": 120}]},
                format="json",
            )
            self.assertEqual(self._buff("overclock").remaining_minutes, 600)
            self.assertIsNone(self._cooldown())

    # FESTIVALS

    def _offers(self):
        c = self._shop()["challenges"]
        return {o["key"] for o in c["raids"] + c["rivals"]}

    def test_festival_challengers_come_and_go_with_it(self):
        with self._at(2026, 12, 21, 12):
            offers = self._offers()
            self.assertIn("santa", offers)
            self.assertIn("krampus", offers)
            self.assertIn("golem", offers)
            self.assertNotIn("jack", offers)
            self.assertEqual(self._shop()["festival"]["active"]["id"], "christmas")
        with self._at(2026, 12, 27, 12):
            offers = self._offers()
            self.assertNotIn("santa", offers)
            self.assertIsNone(self._shop()["festival"]["active"])
            self.assertEqual(self._buy_status("rival_santa"), 400)

    def test_new_year_runs_across_the_turn_of_the_year(self):
        for args in ((2026, 12, 31, 12), (2027, 1, 3, 12)):
            with self._at(*args):
                self.assertEqual(self._shop()["festival"]["active"]["id"], "newyear")
        with self._at(2027, 1, 4, 12):
            self.assertIsNone(self._shop()["festival"]["active"])

    def test_santa_only_works_on_the_twenty_fourth(self):
        from datetime import date as d
        from .challenges import rival_day

        minutes = lambda day: sum(s[1] for s in rival_day("santa", day))
        self.assertLess(minutes(d(2026, 12, 21)), 60)
        self.assertGreater(minutes(d(2026, 12, 24)), 400)

    def test_rudolph_appears_after_santa_is_beaten(self):
        with self._at(2026, 12, 21, 12):
            self.assertNotIn("rudolph", self._offers())
            self.assertEqual(self._buy_status("rival_rudolph"), 400)
            self.assertEqual(self._buy_status("rival_santa"), 201)
            self._log(600)
        with self._at(2026, 12, 24, 12, 1):
            self.assertEqual(self._shop()["last_challenge"]["outcome"], "won")
            self.assertIn("rudolph", self._offers())

    def test_jack_only_takes_hits_at_night(self):
        with self._at(2026, 10, 27, 12):
            self.assertEqual(self._buy_status("raid_jack"), 201)
            self.assertEqual(self._log(60)["challenge_hit"]["hit"], "miss")
        with self._at(2026, 10, 27, 22):
            self.assertEqual(self._log(60)["challenge_hit"]["damage"], 60)

    def test_the_ghost_only_shows_itself_in_the_small_hours(self):
        with self._at(2026, 10, 27, 12):
            self.assertNotIn("ghost", self._offers())
        with self._at(2026, 10, 27, 3):
            self.assertIn("ghost", self._offers())

    def test_limited_furniture_sells_only_during_its_festival(self):
        open_the_shop(self.user)
        from .furniture import shop_lineup

        with self._at(2026, 12, 21, 12):
            lineup = shop_lineup(self.user)
            self.assertIn("xmas_wreath", lineup["items"])
            self.assertNotIn("hw_web", lineup["items"])
            self.assertEqual(self._buy_status("xmas_wreath"), 201)
        with self._at(2026, 12, 28, 12):
            self.assertNotIn("xmas_candy_cane", shop_lineup(self.user)["items"])
            self.assertEqual(self._buy_status("xmas_candy_cane"), 400)

    def test_a_limited_piece_never_appears_in_the_regular_rotation(self):
        from .furniture import _TIER_BASES, FURNITURE

        for bases in _TIER_BASES.values():
            for base in bases:
                self.assertNotIn("event", FURNITURE[base])

    def test_five_stars_wish_a_limited_piece_for_free(self):
        open_the_shop(self.user)
        self._set_stars(5)
        with self._at(2026, 12, 21, 12):
            res = self.client.post(
                "/api/bits/starlight/", {"use": "festival", "item_id": "hw_web"}, format="json"
            )
            self.assertEqual(res.status_code, 400)  # not this festival's
            self.assertEqual(self._stars(), 5)
            res = self.client.post(
                "/api/bits/starlight/", {"use": "festival", "item_id": "xmas_wreath"}, format="json"
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(self._stars(), 0)
            self.assertTrue(BitPurchase.objects.filter(user=self.user, item_id="xmas_wreath").exists())

    # What study earns

    def test_a_trophy_cannot_be_bought(self):
        StudyLog.objects.filter(user=self.user).delete()
        StudyLog.objects.create(user=self.user, duration_minutes=60000)
        self.assertEqual(self._buy_status("trophy_500h"), 400)

    def test_a_limited_piece_cannot_be_held_past_its_festival(self):
        with self._at(2026, 12, 21, 12):
            res = self.client.post("/api/room/reserve/", {"item_id": "xmas_wreath"}, format="json")
            self.assertEqual(res.status_code, 400)

    # Export, then import: the same field names the client writes

    def _exported(self):
        """What the JSON export holds for the account's logs right now."""
        cats = {c.id: c.code for c in Category.objects.filter(user=self.user)}
        logs = []
        for log in StudyLog.objects.filter(user=self.user):
            logs.append(
                {
                    "id": log.id,
                    "categoryId": log.category_id,
                    "categoryCode": cats.get(log.category_id),
                    "date": log.date.isoformat(),
                    "durationMinutes": log.duration_minutes,
                    "topic": "",
                    "isPublicToHub": True,
                    "createdAt": log.created_at.isoformat(),
                    "bonusBits": log.bonus_bits,
                    "bonusItem": log.bonus_item,
                    "editableUntil": "2099-01-01T00:00:00Z",
                }
            )
        categories = [
            {"code": c.code, "name": c.name, "color": c.color, "weeklyTargetHours": 5}
            for c in Category.objects.filter(user=self.user)
        ]
        return {"user": "operator", "bits": {"balance": 1}, "categories": categories, "logs": logs}

    def _import_backup(self, backup):
        return self.client.post("/api/logs/import-backup/", backup, format="json")

    def _roundtrip_setup(self):
        self._set_stars(0)
        with self._at(2026, 3, 1, 12):
            self._log(30)  # lit
        with self._at(2026, 3, 2, 12):
            self._buy("overclock")
            self._log(60)  # a buff paid: unlit
            self.client.post("/api/bits/cancel/", {}, format="json")
        with self._at(2026, 3, 3, 12):
            self._log(30, self.code)  # lit
            self._log(45, self.code)  # same day

    def test_a_round_trip_keeps_the_stars_and_the_logs(self):
        self._roundtrip_setup()
        with self._at(2026, 3, 4, 12):
            before = self._starlight()
            self.assertEqual(before["days"], ["2026-03-01", "2026-03-03"])
            backup = self._exported()
            shape = sorted(
                (str(l["categoryCode"]), l["date"], l["durationMinutes"], l["createdAt"], l["bonusItem"])
                for l in backup["logs"]
                if l["durationMinutes"] <= 1440  # the fixture's oversized funding log
            )
            self.client.delete("/api/logs/clear-all/")
            self.assertEqual(self._import_backup(backup).status_code, 201)
            after = self._starlight()
            self.assertEqual(after["days"], before["days"])
            self.assertEqual(after["stars"], before["stars"])
            again = sorted(
                (str(l["categoryCode"]), l["date"], l["durationMinutes"], l["createdAt"], l["bonusItem"])
                for l in self._exported()["logs"]
                if l["durationMinutes"] < 1440
            )
            self.assertEqual(again, shape)
            # The buff's BITS stay gone: only the base rate comes back.
            self.assertFalse(StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists())

    def test_importing_the_same_backup_twice_changes_nothing(self):
        self._roundtrip_setup()
        with self._at(2026, 3, 4, 12):
            backup = self._exported()
            self.client.delete("/api/logs/clear-all/")
            self._import_backup(backup)
            count = StudyLog.objects.filter(user=self.user).count()
            stars = self._stars()
            res = self._import_backup(backup)
            self.assertEqual(res.data["imported_logs"], 0)
            self.assertEqual(StudyLog.objects.filter(user=self.user).count(), count)
            self.assertEqual(self._stars(), stars)

    def test_a_backup_from_before_stars_existed_still_imports(self):
        with self._at(2026, 3, 4, 12):
            self.client.delete("/api/logs/clear-all/")
            res = self._import_backup(
                {"logs": [{"date": "2026-03-01", "durationMinutes": 60, "createdAt": "2026-03-01T03:00:00Z", "starlight": {"stars": 14}}], "starlight": {"stars": 14, "days": []}}
            )
            self.assertEqual(res.status_code, 201)
            self.assertEqual(self._stars(), 1)

    def test_a_damaged_backup_never_breaks_the_import(self):
        now_logs = [
            {"date": "2026-13-45", "durationMinutes": "soon", "createdAt": "2026-13-45T00:00:00Z"},
            {"date": None, "durationMinutes": None, "createdAt": "not a date"},
            {"date": "2026-03-01", "durationMinutes": -5, "bonusItem": {"x": 1}},
            {"date": "2026-03-01", "durationMinutes": 99999, "bonusItem": "not_a_buff"},
            "garbage",
            None,
            7,
        ]
        with self._at(2026, 3, 4, 12):
            self.client.delete("/api/logs/clear-all/")
            res = self._import_backup({"categories": "nope", "logs": now_logs})
            self.assertEqual(res.status_code, 201)
            self.assertEqual(res.data["imported_logs"], 4)
            self.assertEqual(self._shop()["bits"]["spent"], 0)
            self.assertFalse(StudyLog.objects.exclude(bonus_item="").filter(user=self.user).exists())

    def test_a_backup_that_is_not_an_object_is_refused(self):
        for body in ([1, 2], "text", 7):
            res = self.client.post("/api/logs/import-backup/", body, format="json")
            self.assertEqual(res.status_code, 400)

    def test_a_backup_too_large_is_refused_rather_than_cut_short(self):
        logs = [{"date": "2026-03-01", "durationMinutes": 1}] * 20001
        res = self._import_backup({"logs": logs})
        self.assertEqual(res.status_code, 400)
        self.assertFalse(StudyLog.objects.filter(user=self.user, duration_minutes=1).exists())

    def test_a_commit_time_ahead_of_now_is_not_kept(self):
        with self._at(2026, 3, 4, 12):
            self._import_backup(
                {"logs": [{"date": "2026-03-01", "durationMinutes": 77, "createdAt": "2099-01-01T00:00:00Z"}]}
            )
            log = StudyLog.objects.get(user=self.user, duration_minutes=77)
            self.assertLess(log.created_at.year, 2099)

    # A rival's life outside their desk

    def test_every_rival_has_a_life_outside_their_desk(self):
        from .challenges import RIVALS, _life_of
        from datetime import date as d

        for key in RIVALS:
            for day in (d(2026, 3, 2), d(2026, 3, 7)):  # a Monday and a Saturday
                spans = _life_of(key, day)
                self.assertTrue(spans, key)
                for start, end, label in spans:
                    self.assertTrue(0 <= start < end <= 1440, (key, start, end))
                    self.assertLessEqual(len(label), 24, label)

    def test_a_duel_says_what_the_rival_is_up_to(self):
        with self._at(2026, 3, 2, 12):
            self._buy("rival_orion")
            life = self._shop()["active_challenge"]["life"]
            self.assertTrue(life)
            self.assertIn("AT SCHOOL", {span["label"] for span in life})

    def test_oni_takes_double_from_short_logs(self):
        with self._at(2027, 2, 2, 12):
            self.assertEqual(self._buy_status("raid_oni"), 201)
            self.assertEqual(self._log(30)["challenge_hit"]["damage"], 60)
            self.assertEqual(self._log(31)["challenge_hit"]["damage"], 31)

    def test_every_festival_has_someone_and_something_to_buy(self):
        from .challenges import RAIDS, RIVALS
        from .festivals import FESTIVALS
        from .furniture import event_pieces

        for festival in FESTIVALS:
            who = [s for s in [*RAIDS.values(), *RIVALS.values()] if s.get("event") == festival["id"]]
            self.assertTrue(who, festival["id"])
            self.assertTrue(event_pieces(festival["id"]), festival["id"])
            named = {s["name"] for s in who}
            self.assertTrue(set(festival["challengers"]) <= named, festival["id"])

    def test_no_two_festivals_share_a_day(self):
        from datetime import date as d
        from .festivals import FESTIVALS, _in_span

        for offset in range(366):
            day = d(2028, 1, 1) + timedelta(days=offset)
            self.assertLessEqual(sum(_in_span(f, day) for f in FESTIVALS), 1, day)

    # Holes found in review

    def test_back_dating_lights_no_star(self):
        self._set_stars(0)
        with self._at(2026, 3, 20, 12):
            for days in (3, 10, 30):
                res = self.client.post(
                    "/api/logs/",
                    {"duration_minutes": 1, "category": self.math.id, "date": (date(2026, 3, 20) - timedelta(days=days)).isoformat()},
                    format="json",
                ).data
                self.assertNotIn("star_lit", res)
            self.assertEqual(self._stars(), 0)

    def test_a_log_a_little_late_still_lights_its_day(self):
        self._set_stars(0)
        with self._at(2026, 3, 20, 12):
            res = self.client.post(
                "/api/logs/",
                {"duration_minutes": 30, "category": self.math.id, "date": "2026-03-18"},
                format="json",
            ).data
            self.assertEqual(res["star_lit"][0]["stars"], 1)
            self.assertEqual(self._starlight()["days"], ["2026-03-18"])

    def test_a_trophy_left_in_a_room_is_dropped_and_cannot_be_placed(self):
        open_the_shop(self.user)
        from .furniture import inventory

        StudyLog.objects.filter(user=self.user).delete()
        StudyLog.objects.create(user=self.user, duration_minutes=60000)
        self.assertNotIn("trophy_100h", inventory(self.user))
        room = self.client.get("/api/room/").data
        layout = {
            "wall": room["layout"]["wall"],
            "floor": room["layout"]["floor"],
            "items": [{"id": "trophy_100h", "x": 0, "y": 8}],
        }
        self.assertEqual(self.client.put("/api/room/", {"layout": layout}, format="json").status_code, 400)
        UserProfile.objects.filter(user=self.user).update(room_layout=layout)
        room = self.client.get("/api/room/").data
        self.assertEqual(room["layout"]["items"], [])
        self.assertEqual(self.client.put("/api/room/", {"layout": room["layout"]}, format="json").status_code, 200)

    def test_import_survives_numbers_and_dates_out_of_range(self):
        body = '{"categories":[{"code":"X\\u0000Y","name":"N\\u0000M","weeklyTargetHours":1e999}],"logs":[{"date":"2026-03-01","durationMinutes":1e999,"createdAt":"0001-01-01T00:00:00+14:00","categoryCode":"XY"}]}'
        with self._at(2026, 3, 4, 12):
            res = self.client.post("/api/logs/import-backup/", body, content_type="application/json")
            self.assertEqual(res.status_code, 201, res.content)
            self.assertEqual(res.data["imported_logs"], 1)

    def test_a_future_commit_time_is_recognised_on_the_second_import(self):
        backup = {"logs": [{"date": "2026-03-01", "durationMinutes": 77, "createdAt": "2099-01-01T00:00:00Z"}]}
        with self._at(2026, 3, 4, 12):
            self.assertEqual(self._import_backup(backup).data["imported_logs"], 1)
            res = self._import_backup(backup)
            self.assertEqual(res.data["imported_logs"], 0)
            self.assertEqual(StudyLog.objects.filter(user=self.user, duration_minutes=77).count(), 1)

    def test_too_many_categories_are_refused(self):
        res = self._import_backup({"logs": [], "categories": [{"code": "X", "name": "X"}] * 1001})
        self.assertEqual(res.status_code, 400)

    def test_three_heads_share_the_whole_of_the_river(self):
        with self._at(2027, 7, 3, 12):
            self._buy("raid_river", categories=[self.math.id, self.code.id, self.spare.id])
            self.assertEqual(self._hp(), 1000)

@without_festival_pass
class InvertedAndAttackTests(APITestCase):
    """INVERTED challengers and bosses that hit back (challenges.py)."""

    def setUp(self):
        for name, value in (("active_on", None), ("is_active", False)):
            patcher = mock.patch(f"tracker.festivals.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        from zoneinfo import ZoneInfo

        self.tokyo = ZoneInfo("Asia/Tokyo")
        self.user = User.objects.create_user(
            username="inverter", email="inverter@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "Asia/Tokyo"})
        with self._at(2026, 1, 1):
            StudyLog.objects.create(user=self.user, duration_minutes=60 * 600)  # 60,000 BITS
        self.a = Category.objects.create(user=self.user, code="AA", name="A")
        self.b = Category.objects.create(user=self.user, code="BB", name="B")

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=self.tokyo)
        )

    def _buy(self, item_id, **extra):
        return self.client.post("/api/bits/buy/", {"item_id": item_id, **extra}, format="json")

    def _log(self, minutes, category=None):
        res = self.client.post(
            "/api/logs/",
            {"category": category.id if category else None, "duration_minutes": minutes, "topic": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _shop(self):
        return self.client.get("/api/bits/").data

    def _beat(self, item_id, times=INVERT_AT):
        kind = "down" if item_id.startswith("raid_") else "won"
        for i in range(times):
            with self._at(2026, 1, 2 + i):
                BitPurchase.objects.create(
                    user=self.user,
                    item_id=item_id,
                    price=0,
                    expires_at=timezone.now(),
                    remaining_uses=0,
                    state={"outcome": kind},
                )

    def _offer(self, key, table="raids"):
        return next(r for r in self._shop()["challenges"][table] if r["key"] == key)

    # ---- unlocking
    def test_the_other_side_shows_after_a_win_and_opens_after_three(self):
        with self._at(2026, 3, 2, 12):
            self.assertIsNone(self._offer("golem")["inversion"])
            self.assertEqual(self._buy("raid_golem_inverted").status_code, 400)
            self._beat("raid_golem", 1)
            step = self._offer("golem")["inversion"]
            self.assertEqual((step["wins"], step["need"], step["offer"]), (1, INVERT_AT, None))
            self.assertEqual(self._buy("raid_golem_inverted").status_code, 400)
            self._beat("raid_golem", INVERT_AT - 1)
            offer = self._offer("golem")["inversion"]["offer"]
            self.assertEqual(offer["item_id"], "raid_golem_inverted")
            self.assertEqual(offer["hp"], 3000)
            self.assertEqual(self._buy("raid_golem_inverted").status_code, 201)

    def test_escapes_and_forfeits_do_not_count(self):
        for outcome in ("escaped", "forfeit"):
            BitPurchase.objects.create(
                user=self.user, item_id="raid_golem", price=0,
                expires_at=timezone.now(), remaining_uses=0, state={"outcome": outcome},
            )
        self.assertIsNone(self._offer("golem")["inversion"])

    def test_inverted_challengers_stay_off_the_main_lists(self):
        shop = self._shop()["challenges"]
        for row in shop["raids"] + shop["rivals"]:
            self.assertFalse(row["key"].endswith("_inverted"))

    def test_only_regulars_have_another_side(self):
        for table, inverted in ((RAIDS, INVERTED_RAIDS), (RIVALS, INVERTED_RIVALS)):
            self.assertEqual(
                {spec["inverted_of"] for spec in inverted.values()},
                {k for k, s in table.items() if not s.get("event") and not s.get("inverted_of")},
            )

    # ---- first clear
    def test_the_first_clear_pays_a_bonus_and_later_ones_do_not(self):
        self._beat("raid_titan")
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._offer("titan")["inversion"]["offer"]["first_bonus"], 4000)
            BitPurchase.objects.create(
                user=self.user, item_id="raid_titan_inverted", price=0,
                expires_at=timezone.now(), remaining_uses=0, state={"outcome": "down"},
            )
            self.assertEqual(self._offer("titan")["inversion"]["offer"]["first_bonus"], 0)

    # ---- raid rules
    def test_golem_inverted_only_takes_short_logs(self):
        self._beat("raid_golem")
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem_inverted")
            self.assertEqual(self._log(60)["challenge_hit"]["hit"], "block")
            hit = self._log(59)["challenge_hit"]
            self.assertEqual((hit["hit"], hit["damage"], hit["hp"]), ("hit", 59, 3000 - 59))

    def test_nightmare_inverted_heals_at_noon_and_midnight(self):
        self._beat("raid_nightmare")
        with self._at(2026, 3, 2, 9):
            self._buy("raid_nightmare_inverted")
            self._log(180)  # crit: 270
        with self._at(2026, 3, 2, 11):
            self.assertEqual(self._shop()["active_challenge"]["hp"], 3000 - 270)
        with self._at(2026, 3, 2, 13):
            self.assertEqual(self._shop()["active_challenge"]["hp"], 3000 - 150)
        with self._at(2026, 3, 3, 1):
            self.assertEqual(self._shop()["active_challenge"]["hp"], 3000 - 30)

    def test_hydra_inverted_regrows_the_other_heads(self):
        self._beat("raid_hydra")
        with self._at(2026, 3, 2, 12):
            res = self._buy("raid_hydra_inverted", categories=[self.a.id, self.b.id])
            self.assertEqual(res.status_code, 201, res.data)
            self._log(180, self.b)  # 270 off head B
            for _ in range(6):
                self._log(180, self.a)  # 1,500 of A's 1,500 HP: 270 each
            heads = {h["code"]: h["hp"] for h in self._shop()["active_challenge"]["heads"]}
            self.assertEqual(heads["AA"], 0)
            self.assertEqual(heads["BB"], 1500 - 270 + 270)  # a quarter would pass its full HP

    def test_warden_inverted_heals_after_a_short_day(self):
        self._beat("raid_warden")
        with self._at(2026, 3, 2, 12):
            self._buy("raid_warden_inverted")
            self._log(180)
        with self._at(2026, 3, 3, 12):
            self._log(119)  # a crit: 178
        with self._at(2026, 3, 4, 1):
            # Mar 3 had 119 minutes: under the 2 hours, so it heals 4 hours.
            self.assertEqual(self._shop()["active_challenge"]["hp"], 3600 - 270 - 178 + 240)

    def test_phantom_inverted_needs_a_change_of_category(self):
        self._beat("raid_phantom")
        with self._at(2026, 3, 2, 12):
            self._buy("raid_phantom_inverted")
            self.assertEqual(self._log(30, self.a)["challenge_hit"]["hit"], "hit")
            self.assertEqual(self._log(30, self.a)["challenge_hit"]["hit"], "miss")
            self.assertEqual(self._log(30, self.b)["challenge_hit"]["hit"], "hit")
            self.assertEqual(self._log(30, self.a)["challenge_hit"]["hit"], "hit")

    def test_phantom_inverted_needs_two_categories(self):
        self._beat("raid_phantom")
        self.b.delete()
        self.assertFalse(self._offer("phantom")["inversion"]["offer"]["available"])
        self.assertEqual(self._buy("raid_phantom_inverted").status_code, 400)

    def test_titan_inverted_takes_no_crits(self):
        self._beat("raid_titan")
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan_inverted")
            hit = self._log(120)["challenge_hit"]
            self.assertEqual((hit["hit"], hit["damage"]), ("hit", 120))

    # ---- duel rules
    def _commit_at(self, *when, minutes=60, category=None):
        with self._at(*when):
            return self._log(minutes, category)

    def test_orion_inverted_counts_only_morning_sessions(self):
        self._beat("rival_orion")
        with self._at(2026, 3, 2, 5):
            self._buy("rival_orion_inverted")
        self._commit_at(2026, 3, 2, 9)  # began 08:00
        self._commit_at(2026, 3, 2, 12, 30)  # began 11:30
        self._commit_at(2026, 3, 2, 13, 0)  # began 12:00: too late
        with self._at(2026, 3, 2, 14):
            self.assertEqual(self._shop()["active_challenge"]["mine"], 120)

    def test_nova_inverted_counts_across_midnight(self):
        self._beat("rival_nova")
        with self._at(2026, 3, 2, 5):
            self._buy("rival_nova_inverted")
        self._commit_at(2026, 3, 2, 21)  # began 20:00
        self._commit_at(2026, 3, 3, 1)  # began 00:00
        self._commit_at(2026, 3, 3, 12)  # daytime
        with self._at(2026, 3, 3, 13):
            self.assertEqual(self._shop()["active_challenge"]["mine"], 120)

    def test_kai_inverted_counts_only_short_logs(self):
        self._beat("rival_kai")
        with self._at(2026, 3, 2, 12):
            self._buy("rival_kai_inverted")
            self._log(30)
            self._log(31)
            self.assertEqual(self._shop()["active_challenge"]["mine"], 30)

    def test_rush_inverted_counts_only_the_last_round(self):
        self._beat("rival_rush")
        with self._at(2026, 3, 2, 12):
            self._buy("rival_rush_inverted")
            self._log(300)
        with self._at(2026, 3, 4, 13):
            self._log(60)
            duel = self._shop()["active_challenge"]
            self.assertEqual(duel["mine"], 60)
            self.assertEqual(duel["days"][0]["mine"], 0)

    def test_mika_inverted_must_win_every_round(self):
        self._beat("rival_mika")
        with self._at(2026, 3, 2, 12):
            self._buy("rival_mika_inverted")
            self._log(1000)
        with self._at(2026, 3, 3, 13):
            self._log(1000)
        # Ahead on the total, but nothing in round three.
        with self._at(2026, 3, 5, 13):
            last = self._shop()["last_challenge"]
            self.assertEqual((last["outcome"], last["payout"]), ("lost", 0))

    def test_ace_inverted_studies_fourteen_hours(self):
        for offset in range(0, 21):
            day = date(2026, 3, 1) + timedelta(days=offset)
            total = sum(n for _, n, _ in rival_day("ace_inverted", day))
            self.assertTrue(760 <= total <= 920, (day, total))

    def test_inverted_schedules_never_overlap(self):
        for key in INVERTED_RIVALS:
            for offset in range(60):
                sessions = rival_day(key, date(2026, 3, 1) + timedelta(days=offset))
                for (s, n, _), (s2, _, _) in zip(sessions, sessions[1:]):
                    self.assertLess(s + n, s2 + 1, key)

    # ---- attacks (every 6 hours whatever you do, a counter for every hit, all off the bounty: attacks.py)
    def _struck(self):
        return self._shop()["active_challenge"]["struck"]

    def test_a_boss_attacks_every_six_hours_and_nothing_parries_it(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            start = self._shop()["bits"]["balance"]
        with self._at(2026, 3, 2, 19):
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 85)  # 18:00
            self.assertEqual(shop["bits"]["balance"], start)  # off the bounty, not the wallet
            self.assertEqual(shop["active_challenge"]["loot"], shop["active_challenge"]["full_loot"] - 85)
        with self._at(2026, 3, 2, 23):
            hit = self._log(60)["challenge_hit"]
            self.assertEqual(hit["counter"], 42)
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 127)
            self.assertEqual(shop["bits"]["balance"], start + 100)
        with self._at(2026, 3, 3, 1):
            self.assertEqual(self._struck(), 212)  # midnight's lands, studied or not
        with self._at(2026, 3, 3, 7):
            self.assertEqual(self._struck(), 297)

    def test_a_blocked_log_draws_no_counter(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
        with self._at(2026, 3, 2, 17):
            self.assertEqual(self._log(50)["challenge_hit"]["counter"], 0)
        with self._at(2026, 3, 2, 19):
            self.assertEqual(self._struck(), 40)

    def test_a_boss_never_leaves_the_wallet_short(self):
        from .challenges import RAIDS

        price = RAIDS["titan"]["price"]
        StudyLog.objects.filter(user=self.user).delete()
        with self._at(2026, 1, 1):
            StudyLog.objects.create(user=self.user, duration_minutes=(price + 50) * 60 // 100)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")  # 50 BITS left
        with self._at(2026, 3, 3, 7):
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 85 * 3)
            self.assertEqual(shop["bits"]["balance"], 50)
            self.assertEqual(shop["bank"]["emergency_owed"], 0)

    def test_the_bounty_never_shrinks_below_the_stake(self):
        from .challenges import RAIDS

        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
        # Nearly five days of blows: far more than the bounty above the stake.
        with self._at(2026, 3, 6, 23):
            for _ in range(4):
                self._log(180)
            hit = self._log(180)["challenge_hit"]
            self.assertTrue(hit["down"])
            self.assertEqual(hit["payout"], RAIDS["golem"]["price"])

    def test_attacks_stop_with_the_raid(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
        with self._at(2026, 3, 2, 19):
            self.assertEqual(self._struck(), 85)
            self.assertEqual(self.client.post("/api/bits/challenge/forfeit/").status_code, 200)
        with self._at(2026, 3, 6, 13):
            self._shop()
            self.assertEqual(BitPurchase.objects.get(user=self.user, item_id="raid_titan").struck, 85)

    def test_a_raid_from_before_attacks_stays_peaceful(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            purchase = BitPurchase.objects.get(user=self.user, item_id="raid_golem")
            purchase.state = {"events": []}
            purchase.save(update_fields=["state"])
        with self._at(2026, 3, 4, 13):
            active = self._shop()["active_challenge"]
            self.assertEqual(active["struck"], 0)
            self.assertIsNone(active["attack"])

    def test_deleting_a_hit_takes_its_counter_back(self):
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
        with self._at(2026, 3, 2, 23):
            log = self._log(60)
        with self._at(2026, 3, 3, 1):
            self.assertEqual(self._struck(), 212)
            self.client.delete(f"/api/logs/{log['id']}/")
            self.assertEqual(self._struck(), 170)

    # ---- collection
    def test_the_collection_keeps_the_record(self):
        self._beat("raid_golem")
        records = {r["key"]: r for r in self._shop()["collection"]["records"]}
        self.assertEqual(records["golem"]["wins"], INVERT_AT)
        self.assertTrue(records["golem"]["inverted"]["unlocked"])
        self.assertEqual(records["golem"]["inverted"]["wins"], 0)
        self.assertFalse(records["titan"]["inverted"]["unlocked"])
        self.assertNotIn("ghost", records)  # festival ones only once beaten

    def test_the_record_counts_fights_and_the_first_win(self):
        self._beat("raid_golem", times=2)
        for outcome in ("escaped", "forfeit"):
            BitPurchase.objects.create(
                user=self.user, item_id="raid_golem", price=0, expires_at=timezone.now(),
                remaining_uses=0, state={"outcome": outcome},
            )
        # Still running: not part of the record yet.
        BitPurchase.objects.create(user=self.user, item_id="rival_orion", price=0, remaining_uses=1, state={})
        self._beat("raid_golem_inverted", times=1)
        records = {r["key"]: r for r in self._shop()["collection"]["records"]}
        golem = records["golem"]
        self.assertEqual((golem["fights"], golem["wins"]), (4, 2))
        self.assertEqual(datetime.fromisoformat(golem["first_win"]), datetime(2026, 1, 2, tzinfo=self.tokyo))
        self.assertEqual(golem["title"], "THE STONE WALL")
        self.assertEqual((golem["inverted"]["fights"], golem["inverted"]["wins"]), (1, 1))
        self.assertFalse(golem["inverted"]["unlocked"])  # two wins, not three
        orion = records["orion"]
        self.assertEqual((orion["fights"], orion["wins"], orion["first_win"]), (0, 0, None))
        self.assertEqual(orion["title"], "EARLY RISER")
        self.assertNotIn("trophies", self._shop()["collection"])


@without_festival_pass
class FullBackupTests(APITestCase):
    """An export's `economy` section puts the account back (backup.py)."""

    def setUp(self):
        for name, value in (("active_on", None), ("is_active", False)):
            patcher = mock.patch(f"tracker.festivals.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(
            username="backer", email="backer@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        self.cat = Category.objects.create(user=self.user, code="AA", name="A")

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=dt_timezone.utc)
        )

    def _log(self, minutes):
        res = self.client.post(
            "/api/logs/",
            {"category": self.cat.id, "duration_minutes": minutes, "topic": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _backup(self):
        logs = [
            {
                "date": str(log.date),
                "durationMinutes": log.duration_minutes,
                "categoryCode": log.category.code if log.category else "",
                "createdAt": log.created_at.isoformat(),
                "bonusBits": log.bonus_bits,
                "bonusItem": log.bonus_item,
            }
            for log in StudyLog.objects.filter(user=self.user)
        ]
        categories = [
            {"code": c.code, "name": c.name, "color": c.color, "weeklyTargetHours": c.weekly_target_hours}
            for c in Category.objects.filter(user=self.user)
        ]
        economy = self.client.get("/api/logs/export-economy/").data
        # Through JSON, as the file is.
        return json.loads(
            json.dumps({"categories": categories, "logs": logs, "economy": economy}, default=str)
        )

    def _restore(self, backup):
        res = self.client.post("/api/logs/import-backup/", backup, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _balance(self):
        return self.client.get("/api/bits/").data["bits"]["balance"]

    def _build_up(self):
        """A buffed log, a bought piece, a beaten boss and an arranged room."""
        with self._at(2026, 3, 2, 12):
            for _ in range(5):
                StudyLog.objects.create(user=self.user, category=self.cat, duration_minutes=1200)
            self.client.post("/api/bits/buy/", {"item_id": "warm_up"}, format="json")
            self._log(120)
            self.client.post("/api/bits/cancel/", {}, format="json")
            BitPurchase.objects.create(
                user=self.user, item_id="raid_golem", price=800, payout=1500, struck=75,
                expires_at=timezone.now(), remaining_uses=0, state={"outcome": "down"},
            )
            BitPurchase.objects.create(user=self.user, item_id="wall_plain__mint", price=100)
            layout = {"wall": "wall_plain__mint", "floor": "floor_wood", "items": [{"id": "starter_desk", "x": 6, "y": 7}]}
            piece = FURNITURE["wall_plain__mint"]
            self.assertEqual(piece["layer"], "wall_paint")
            self.assertEqual(self.client.put("/api/room/", {"layout": layout}, format="json").status_code, 200)

    def test_clear_and_restore_gets_the_account_back(self):
        self._build_up()
        with self._at(2026, 3, 2, 13):
            before = self._balance()
            wins = self.client.get("/api/bits/").data["collection"]
            backup = self._backup()
            self.assertEqual(self.client.delete("/api/logs/clear-all/").status_code, 200)
            self.assertEqual(self._balance(), 0)
            result = self._restore(backup)
            self.assertGreaterEqual(result["restored_purchases"], 3)
            self.assertEqual(self._balance(), before)
            self.assertEqual(self.client.get("/api/bits/").data["collection"], wins)
            room = self.client.get("/api/room/").data
            self.assertEqual(room["layout"]["wall"], "wall_plain__mint")
            self.assertEqual(room["inventory"]["wall_plain__mint"], 1)
            self.assertTrue(StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists())

    def test_restoring_twice_adds_nothing(self):
        self._build_up()
        with self._at(2026, 3, 2, 13):
            backup = self._backup()
            before = self._balance()
            result = self._restore(backup)
            self.assertEqual(result["restored_purchases"], 0)
            self.assertEqual(self._balance(), before)

    def test_a_file_without_economy_stays_on_the_base_rate(self):
        self._build_up()
        with self._at(2026, 3, 2, 13):
            backup = self._backup()
            del backup["economy"]
            self.client.delete("/api/logs/clear-all/")
            self.assertEqual(self._restore(backup)["restored_purchases"], 0)
            self.assertFalse(StudyLog.objects.filter(user=self.user, bonus_bits__gt=0).exists())

    def test_a_running_challenge_gives_its_fee_back_and_a_running_buff_ends(self):
        with self._at(2026, 3, 2, 12):
            for _ in range(5):
                StudyLog.objects.create(user=self.user, category=self.cat, duration_minutes=1200)
            self.client.post("/api/bits/buy/", {"item_id": "raid_golem"}, format="json")
            self.client.post("/api/bits/buy/", {"item_id": "warm_up"}, format="json")
            backup = self._backup()
            self.client.delete("/api/logs/clear-all/")
            self._restore(backup)
            shop = self.client.get("/api/bits/").data
            self.assertIsNone(shop["active_challenge"])
            self.assertIsNone(shop["active_buff"])
            self.assertFalse(BitPurchase.objects.filter(user=self.user, item_id="raid_golem").exists())
            buff = BitPurchase.objects.get(user=self.user, item_id="warm_up")
            self.assertGreater(buff.refunded, 0)

    def test_junk_in_the_section_is_ignored(self):
        junk = {
            "purchases": [
                1,
                {"item_id": "nope", "created_at": "2026-01-01T00:00:00Z", "price": 5},
                {"item_id": "warm_up", "created_at": "bad", "price": 5},
                {"item_id": "raid_golem", "created_at": "2026-01-01T00:00:00Z", "price": -5,
                 "remaining_uses": 0, "state": {"outcome": "hacked"}},
                {"item_id": "starter_desk", "created_at": "2026-01-01T00:00:00Z", "price": 1},
                {"item_id": "warm_up", "created_at": "2099-01-01T00:00:00Z", "price": 1},
                {"item_id": "raid_golem", "created_at": "2026-01-01T00:00:00Z", "price": True,
                 "remaining_uses": 0, "state": {"outcome": "down", "events": "x"}, "payout": 1e99},
            ],
            "room": {"layout": "x", "slots": [1, {"layout": 3}], "active_slot": 99, "reserve": 5},
            "starlight": {"spends": [1, {"day": 3}], "last_guard": 1, "shop_salt": "x"},
            "preferences": {"week_start": "nope", "language": 5, "timezone": "Nowhere/City"},
        }
        with self._at(2026, 3, 2, 12):
            res = self.client.post("/api/logs/import-backup/", {"logs": [], "economy": junk}, format="json")
            self.assertEqual(res.status_code, 201, res.data)
            self.assertEqual(self.client.get("/api/bits/").status_code, 200)
            self.assertEqual(self.client.get("/api/room/").status_code, 200)
            self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
            self.assertEqual(res.data["restored_purchases"], 1)

    def test_equal_wishes_on_one_day_all_come_back_once(self):
        spends = [{"day": "2026-03-01", "n": 2}, {"day": "2026-03-01", "n": 2}]
        economy = {"starlight": {"spends": spends}}
        for _ in range(2):
            self.client.post("/api/logs/import-backup/", {"logs": [], "economy": economy}, format="json")
        self.assertEqual(UserProfile.objects.get(user=self.user).star_spends, spends)

    def test_too_many_purchases_are_refused_whole(self):
        rows = [{"item_id": "warm_up"}] * 20001
        res = self.client.post("/api/logs/import-backup/", {"logs": [], "economy": {"purchases": rows}}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_a_backup_keeps_an_omen_only_while_that_crate_is_on_the_shelf(self):
        cases = [
            ("2026-03-02T12:00:00Z", True),  # the coming change
            ("2026-03-01T00:00:00Z", False),  # that crate has gone
            ("9999-12-31T00:00:00Z", False),  # no omen outlives its crate
            ("nope", False),
            (None, False),
        ]
        for until, kept in cases:
            UserProfile.objects.filter(user=self.user).update(crate_omen="", crate_omen_until=None)
            economy = {"starlight": {"crate_omen": "warm_up", "crate_omen_until": until}}
            with self._at(2026, 3, 2, 11):
                res = self.client.post("/api/logs/import-backup/", {"logs": [], "economy": economy}, format="json")
                self.assertEqual(res.status_code, 201, until)
                self.assertEqual(self.client.get("/api/bits/").data["starlight"]["omen_id"] == "warm_up", kept, until)

    def test_an_end_time_without_an_offset_cannot_lock_the_shop(self):
        for ended in ("2026-03-02T00:00:00", "2026-03-02", "nope", 5):
            economy = {"purchases": [{
                "item_id": "warm_up", "price": 400, "created_at": "2026-03-01T00:00:00Z",
                "expires_at": "2026-03-01T12:00:00Z", "state": {"ended_at": ended},
            }]}
            BitPurchase.objects.filter(user=self.user).delete()
            with self._at(2026, 3, 2, 1):
                res = self.client.post("/api/logs/import-backup/", {"logs": [], "economy": economy}, format="json")
                self.assertEqual(res.status_code, 201, ended)
                self.assertEqual(self.client.get("/api/bits/").status_code, 200, ended)

    def test_preferences_only_fill_what_is_unset(self):
        UserProfile.objects.update_or_create(user=self.user, defaults={"language": "en"})
        economy = {"preferences": {"language": "ja", "ui_font": "mono", "timezone": "Asia/Tokyo"}}
        self.client.post("/api/logs/import-backup/", {"logs": [], "economy": economy}, format="json")
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.language, "en")
        self.assertEqual(profile.timezone, "Asia/Tokyo")

    def test_the_migration_takes_trophies_out_of_every_room(self):
        from importlib import import_module

        from django.apps import apps

        migration = import_module("tracker.migrations.0029_purchase_struck_and_trophies_leave_rooms")
        trophy = {"id": "trophy_100h", "x": 0, "y": 8}
        desk = {"id": "starter_desk", "x": 6, "y": 7}
        layout = {"wall": "wall_plain", "floor": "floor_wood", "items": [trophy, desk]}
        UserProfile.objects.update_or_create(
            user=self.user,
            defaults={
                "room_layout": layout,
                "room_slots": [{"name": "A", "layout": layout, "saved": layout, "saved_at": None}],
            },
        )
        BitPurchase.objects.create(user=self.user, item_id="trophy_100h", price=0)
        migration.take_trophies_out_of_rooms(apps, None)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.room_layout["items"], [desk])
        self.assertEqual(profile.room_slots[0]["layout"]["items"], [desk])
        self.assertEqual(profile.room_slots[0]["saved"]["items"], [desk])
        self.assertFalse(BitPurchase.objects.filter(item_id="trophy_100h").exists())


class FestivalPassTests(APITestCase):
    """The bar during a festival, and what it pays (festival_pass.py)."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="festive", email="festive@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "UTC"})

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=dt_timezone.utc)
        )

    def _shop(self):
        return self.client.get("/api/bits/").data

    def _log(self, minutes, date_=None):
        body = {"duration_minutes": minutes, "topic": ""}
        if date_:
            body["date"] = date_
        res = self.client.post("/api/logs/", body, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _reach(self, hours):
        for _ in range(hours // 5):
            self._log(300)

    def test_the_goal_follows_the_festivals_length(self):
        with self._at(2026, 11, 2, 12):
            self.assertEqual(self._shop()["festival"]["pass"]["goal"], 7 * 300)  # culture: Nov 1-7
        with self._at(2027, 2, 2, 12):
            self.assertEqual(self._shop()["festival"]["pass"]["goal"], 3 * 300)  # setsubun: Feb 1-3
        with self._at(2027, 8, 2, 12):
            self.assertEqual(self._shop()["festival"]["pass"]["goal"], 31 * 300)  # summer

    def test_no_bar_between_festivals(self):
        with self._at(2026, 6, 2, 12):
            self.assertIsNone(self._shop()["festival"]["pass"])

    def test_steps_pay_bits_and_a_cursor(self):
        with self._at(2026, 11, 2, 12):
            base = 7 * 5 * 8  # BITS per BITS step: 35 goal hours x 8
            self._reach(10)  # past 20% of 35h
            shop = self._shop()
            self.assertEqual(shop["bits"]["payouts"], base)
            self.assertEqual(shop["festival"]["unlocks"], {"cursors": []})
            self._reach(5)
            self.assertEqual(self._shop()["festival"]["unlocks"]["cursors"], ["fest-culture"])
            self._reach(25)
            shop = self._shop()
            self.assertEqual(shop["bits"]["payouts"], base * 6)  # the last step pays three times over
            self.assertTrue(all(s["reached"] for s in shop["festival"]["pass"]["steps"]))

    def _pass(self):
        return self._shop()["festival"]["pass"]

    def _kinds(self):
        return [step["kind"] for step in self._pass()["steps"]]

    def test_a_year_after_the_cursor_its_step_pays_bits(self):
        with self._at(2026, 11, 2, 12):
            self._reach(15)  # the bits step and the cursor
            self.assertEqual(self._kinds(), ["bits", "cursor", "bits", "bits", "bits"])
            self.assertEqual(self._shop()["bits"]["payouts"], 280)
        with self._at(2027, 11, 2, 12):
            self.assertEqual(self._kinds(), ["bits"] * 5)
            self.assertEqual(self._pass()["steps"][1]["bits"], 280)
            self.assertEqual(self._pass()["goal"], 7 * 300)  # the same bar
            self._reach(35)
            shop = self._shop()
            self.assertEqual(shop["bits"]["payouts"], 280 + 280 * 4 + 840)
            self.assertEqual(shop["festival"]["unlocks"]["cursors"], ["fest-culture"])
        with self._at(2028, 11, 2, 12):
            self.assertEqual(self._kinds(), ["bits"] * 5)
            self._reach(15)
            self.assertEqual(self._shop()["bits"]["payouts"], 280 + 1960 + 560)
            self.assertEqual(self._shop()["festival"]["unlocks"]["cursors"], ["fest-culture"])

    def test_missing_the_cursor_leaves_it_on_the_bar_next_year(self):
        with self._at(2026, 11, 2, 12):
            self._reach(10)  # short of the cursor's step at 14 hours
            self._shop()
        with self._at(2027, 11, 2, 12):
            self.assertEqual(self._kinds(), ["bits", "cursor", "bits", "bits", "bits"])
            self._reach(15)
            shop = self._shop()
            self.assertEqual(shop["bits"]["payouts"], 280 + 280)
            self.assertEqual(shop["festival"]["unlocks"]["cursors"], ["fest-culture"])
        with self._at(2028, 11, 2, 12):
            self.assertEqual(self._kinds(), ["bits"] * 5)

    def test_the_bits_step_comes_and_goes_with_the_logs_but_the_cursor_stays(self):
        with self._at(2026, 11, 2, 12):
            self._reach(15)
            self._shop()
        with self._at(2027, 11, 2, 12):
            logs = [self._log(300) for _ in range(3)]
            self.assertEqual(self._shop()["bits"]["payouts"], 280 + 560)
            for log in logs:
                self.client.delete(f"/api/logs/{log['id']}/")
            shop = self._shop()
            self.assertEqual(shop["bits"]["payouts"], 280)
            self.assertEqual(shop["festival"]["unlocks"]["cursors"], ["fest-culture"])
            self.assertEqual(self._kinds(), ["bits"] * 5)

    def test_a_reset_lands_on_the_same_repeat(self):
        with self._at(2026, 11, 2, 12):
            self._reach(15)
            self._shop()
        with self._at(2027, 11, 2, 12):
            self._reach(35)
            before = self._shop()
            for _ in range(2):
                res = self.client.post("/api/bits/reset/", {}, format="json")
                self.assertEqual(res.data["bits"]["payouts"], before["bits"]["payouts"])
                self.assertEqual(res.data["festival"]["unlocks"], before["festival"]["unlocks"])
            self.assertEqual(self._kinds(), ["bits"] * 5)
            self.assertEqual(
                BitPurchase.objects.get(item_id="fest_culture_2026_1").payout, 0
            )
            self.assertEqual(
                BitPurchase.objects.get(item_id="fest_culture_2027_1").payout, 280
            )

    def test_one_festivals_cursor_changes_nothing_on_another_festivals_bar(self):
        with self._at(2026, 11, 2, 12):
            self._reach(15)
        with self._at(2027, 2, 2, 12):
            self.assertEqual(self._kinds(), ["bits", "cursor", "bits", "bits", "bits"])

    def test_reading_twice_pays_once(self):
        with self._at(2026, 11, 2, 12):
            self._reach(35)
            first = self._shop()["bits"]["balance"]
            self.assertEqual(self._shop()["bits"]["balance"], first)
            self.assertEqual(BitPurchase.objects.filter(item_id__startswith="fest_").count(), 5)

    def test_deleting_logs_takes_a_step_back_only_while_it_runs(self):
        with self._at(2026, 11, 2, 12):
            logs = [self._log(300) for _ in range(2)]
            self.assertEqual(self._shop()["bits"]["payouts"], 280)
            self.client.delete(f"/api/logs/{logs[0]['id']}/")
            self.assertEqual(self._shop()["bits"]["payouts"], 0)
            self.client.post("/api/logs/", {"duration_minutes": 300, "topic": ""}, format="json")
            self.assertEqual(self._shop()["bits"]["payouts"], 280)
        with self._at(2026, 11, 9, 12):
            self._shop()
            StudyLog.objects.filter(user=self.user).delete()
            self.assertEqual(self._shop()["bits"]["payouts"], 280)

    def test_a_festival_just_over_still_pays_its_last_logs(self):
        with self._at(2026, 11, 7, 23):
            self._reach(10)
        with self._at(2026, 11, 20, 12):
            self.assertEqual(self._shop()["bits"]["payouts"], 280)

    def test_back_dating_into_a_festival_earns_nothing(self):
        with self._at(2026, 10, 30, 12):
            StudyLog.objects.create(user=self.user, duration_minutes=1200, date=date(2026, 11, 2))
        with self._at(2026, 11, 2, 12):
            self.assertEqual(self._shop()["festival"]["pass"]["minutes"], 0)

    def test_a_bits_reset_keeps_what_the_logs_earned(self):
        with self._at(2026, 11, 2, 12):
            self._reach(35)
            before = self._shop()["festival"]["unlocks"]
            res = self.client.post("/api/bits/reset/", {}, format="json")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data["festival"]["unlocks"], before)
            self.assertEqual(res.data["bits"]["payouts"], 1680)

    def test_logs_alone_bring_every_year_back(self):
        with self._at(2026, 11, 2, 12):
            self._reach(35)
        with self._at(2027, 2, 2, 12):
            self._reach(15)
            logs = [
                {
                    "date": str(log.date),
                    "durationMinutes": log.duration_minutes,
                    "createdAt": log.created_at.isoformat(),
                }
                for log in StudyLog.objects.filter(user=self.user)
            ]
            self.client.delete("/api/logs/clear-all/")
            self.assertEqual(self._shop()["festival"]["unlocks"], {"cursors": []})
            res = self.client.post("/api/logs/import-backup/", {"logs": logs}, format="json")
            self.assertEqual(res.status_code, 201, res.data)
            self.assertEqual(
                self._shop()["festival"]["unlocks"]["cursors"],
                ["fest-culture", "fest-setsubun"],
            )

    def test_committing_after_the_festival_earns_nothing(self):
        user = self.user
        with self._at(2026, 11, 20, 12):
            self._log(1400, "2026-11-05")
            self._log(1400, "2026-11-05")
            self.assertEqual(self._shop()["bits"]["payouts"], 0)
            self.assertFalse(BitPurchase.objects.filter(user=user, item_id__startswith="fest_").exists())

    def test_a_session_past_the_last_midnight_still_counts(self):
        with self._at(2026, 11, 8, 2, 30):
            self._log(420, "2026-11-07")
            self.assertEqual(self._shop()["bits"]["payouts"], 280)

    def test_past_the_grace_it_is_over(self):
        with self._at(2026, 11, 8, 3, 0):
            self._log(420, "2026-11-07")
            self.assertEqual(self._shop()["bits"]["payouts"], 0)

    def test_festivals_before_the_bar_existed_pay_nothing_even_after_a_reset(self):
        with self._at(2026, 10, 28, 12):
            for _ in range(2):
                StudyLog.objects.create(user=self.user, duration_minutes=1400, date=date(2026, 10, 28))
        with self._at(2026, 12, 1, 12):
            self.assertEqual(self._shop()["bits"]["payouts"], 0)
            self.assertEqual(self.client.post("/api/bits/reset/", {}, format="json").data["bits"]["payouts"], 0)

    def test_every_festival_has_its_cursor_file(self):
        for festival in FESTIVAL_LIST:
            self.assertTrue(
                (FRONTEND_ROOM_ART_TS.parent.parent / "public" / "cursors" / f"pixel-{festival_cursor_id(festival['id'])}.svg").exists(),
                festival["id"],
            )

    def test_the_new_year_runs_across_the_change_of_year(self):
        with self._at(2026, 12, 31, 12):
            self._log(300)
            self.assertEqual(self._shop()["festival"]["pass"]["goal"], 4 * 300)
        with self._at(2027, 1, 2, 12):
            self._log(300)
            self.assertEqual(self._shop()["festival"]["pass"]["minutes"], 600)

    def test_a_reward_row_does_not_get_in_the_way_of_a_backup(self):
        with self._at(2026, 11, 2, 12):
            self._reach(35)
            before = self._shop()["bits"]["balance"]
            economy = self.client.get("/api/logs/export-economy/").data
            logs = [
                {"date": str(l.date), "durationMinutes": l.duration_minutes, "createdAt": l.created_at.isoformat()}
                for l in StudyLog.objects.filter(user=self.user)
            ]
            self.client.delete("/api/logs/clear-all/")
            payload = json.loads(json.dumps({"logs": logs, "economy": economy}, default=str))
            self.assertEqual(self.client.post("/api/logs/import-backup/", payload, format="json").status_code, 201)
            self.assertEqual(self._shop()["bits"]["balance"], before)


@without_festival_pass
class BuffTimingTests(APITestCase):
    """What each card says about when the buff starts, against what it really does."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="timer", email="timer@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "Asia/Tokyo"})
        StudyLog.objects.create(user=self.user, duration_minutes=60 * 200)

    def _at(self, *parts):
        moment = datetime(2026, *parts, tzinfo=ZoneInfo("Asia/Tokyo"))
        return mock.patch("django.utils.timezone.now", return_value=moment)

    def _timing(self, item_id):
        offers = self.client.get("/api/bits/").data["buffs"]
        return next(b["timing"] for b in offers if b["item_id"] == item_id)

    def _says(self, item_id, state, starts):
        timing = self._timing(item_id)
        self.assertEqual((timing["state"], timing["starts"]), (state, starts), item_id)

    def test_plain_buffs_start_now_and_end_when_they_would(self):  # Tuesday afternoon
        with self._at(11, 3, 15):
            for item_id in ("warm_up", "overclock", "deep_dive", "focus_chip", "lucky_byte", "lunar_tide"):
                self._says(item_id, "now", "NOW")
            ends = self._timing("warm_up")["ends_at"]
            self.client.post("/api/bits/buy/", {"item_id": "warm_up"}, format="json")
            self.assertEqual(ends, self.client.get("/api/bits/").data["active_buff"]["expires_at"])

    def test_the_contract_always_starts_tomorrow_even_just_after_midnight(self):
        for parts in ((11, 3, 0, 20), (11, 3, 23, 50)):
            with self._at(*parts):
                self._says("iron_contract", "later", "TOMORROW 00:00")

    def test_early_bird_follows_the_morning(self):
        for hour, state, starts in ((3, "later", "TODAY 05:00"), (7, "now", "NOW"), (9, "later", "TOMORROW 05:00")):
            with self._at(11, 3, hour):
                self._says("early_bird", state, starts)

    def test_night_shift_follows_the_night(self):
        for hour, state, starts in ((0, "now", "NOW"), (1, "now", "NOW"), (2, "later", "TONIGHT 22:00"), (21, "later", "TONIGHT 22:00"), (22, "now", "NOW")):
            with self._at(11, 3, hour):
                self._says("night_shift", state, starts)

    def test_weekend_surge_goes_by_the_calendar(self):
        with self._at(11, 6, 23):  # Friday
            self._says("weekend_surge", "later", "SATURDAY 00:00")
        with self._at(11, 7, 0, 5):  # Saturday
            self._says("weekend_surge", "now", "NOW")
        with self._at(11, 8, 23):  # Sunday
            self._says("weekend_surge", "now", "NOW")
        with self._at(11, 9, 0, 5):  # Monday
            self._says("weekend_surge", "later", "SATURDAY 00:00")

    def test_the_rest(self):
        with self._at(11, 3, 15):
            self._says("hyperdrive", "now", "NOW")
            self.assertIn("From tomorrow", self._timing("hyperdrive")["note"])
            self._says("storm_runner", "waiting", "ROUGH WEATHER")
            crate = self._timing("mystery_crate")
            self.assertEqual(crate["state"], "waiting")
            self.assertIsNone(crate["ends_at"])

    def test_every_buff_has_a_timing(self):
        with self._at(11, 3, 15):
            for offer in self.client.get("/api/bits/").data["buffs"]:
                self.assertTrue(offer["timing"]["starts"], offer["item_id"])
                self.assertTrue(offer["timing"]["note"], offer["item_id"])


class BreakEvenTests(APITestCase):
    """What each card says it takes to get the price back, against what really pays."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="even", email="even@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "Asia/Tokyo"})
        StudyLog.objects.create(user=self.user, duration_minutes=60 * 200)

    def _at(self, *parts):
        moment = datetime(2026, *parts, tzinfo=ZoneInfo("Asia/Tokyo"))
        return mock.patch("django.utils.timezone.now", return_value=moment)

    def _pays(self, item_id, logs):
        """Buys it, commits (when, minutes) logs, and returns the bonus they earned."""
        total = 0
        with self._at(*logs[0][0]):
            self.assertEqual(
                self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json").status_code, 201
            )
        for parts, minutes in logs:
            with self._at(*parts):
                res = self.client.post("/api/logs/", {"duration_minutes": minutes, "topic": ""}, format="json")
                self.assertEqual(res.status_code, 201, res.data)
                total += res.data["bonus_bits"]
        return total

    def test_every_card_says(self):
        expected = {
            "warm_up": "4H",
            "overclock": "6H",
            "storm_runner": "6H",
            "category_lock": "9H",
            "hyperdrive": "12H",
            "weekend_surge": "12H",
            "lunar_tide": "5H AT FULL MOON",
            "early_bird": "4H, OVER 2 MORNINGS",
            "night_shift": "ON NIGHT 3, AT 3H A NIGHT",
            "focus_chip": "8 LOGS OF 50M+",
            "lucky_byte": "ABOUT 15H, ON AVERAGE",
            "deep_dive": "2 LOGS OF 4H, OR 4 OF 2H",
            "iron_contract": "ALL 3 DAYS DONE",
            "mystery_crate": "DEPENDS ON THE DRAW",
        }
        offers = {b["item_id"]: b["break_even"] for b in self.client.get("/api/bits/").data["buffs"]}
        self.assertEqual(offers, expected)

    def test_hours_really_cover_the_price(self):
        self.assertEqual(self._pays("warm_up", [((3, 2, 12), 180), ((3, 2, 18), 60)]), 400)

    def test_a_day_of_overclock_really_covers_it(self):
        self.assertEqual(self._pays("overclock", [((3, 2, 12), 180), ((3, 2, 18), 180)]), 600)

    def test_two_mornings_really_cover_early_bird(self):
        self.assertEqual(self._pays("early_bird", [((3, 2, 8), 120), ((3, 3, 8), 120)]), 800)

    def test_the_third_night_really_covers_night_shift(self):
        paid = self._pays(
            "night_shift", [((3, 2, 23), 180), ((3, 3, 23), 180), ((3, 4, 23), 60)]
        )
        self.assertGreaterEqual(paid, 900)
        self.assertLess(paid - 200, 900)

    def test_logs_really_cover_focus_chip(self):
        self.assertEqual(self._pays("focus_chip", [((3, 2, 8 + i), 50) for i in range(8)]), 800)

    def test_deep_dive_either_way(self):
        self.assertGreaterEqual(self._pays("deep_dive", [((3, 2, 12), 240), ((3, 2, 18), 240)]), 1200)

    def test_deep_dive_the_long_way_round(self):
        logs = [((3, 2, 8 + 3 * i), 120) for i in range(4)]
        self.assertEqual(self._pays("deep_dive", logs), 1200)


class BuffCooldownTests(APITestCase):
    """Each buff has its own timer after it ends (economy.buff_cooldowns)."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="cooler", email="cooler@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        with self._at(2026, 1, 1):
            StudyLog.objects.create(user=self.user, duration_minutes=60 * 200)

    def _at(self, *args):
        return mock.patch(
            "django.utils.timezone.now", return_value=datetime(*args, tzinfo=dt_timezone.utc)
        )

    def _buy(self, item_id):
        return self.client.post("/api/bits/buy/", {"item_id": item_id}, format="json")

    def _use_up_warm_up(self):
        """Bought at 10:00, used up by the session that ends at 15:00 on Mar 2."""
        with self._at(2026, 3, 2, 10):
            self.assertEqual(self._buy("warm_up").status_code, 201)
        self._five_hours()

    def _five_hours(self):
        for hour, minutes in ((13, 180), (15, 120)):
            with self._at(2026, 3, 2, hour):
                res = self.client.post("/api/logs/", {"duration_minutes": minutes, "topic": ""}, format="json")
                self.assertEqual(res.status_code, 201, res.data)

    def test_every_buff_has_a_wait_of_its_own(self):
        with self._at(2026, 3, 2, 12):
            offers = {b["item_id"]: b for b in self.client.get("/api/bits/").data["buffs"]}
        self.assertEqual(offers["warm_up"]["cooldown_hours"], 6)
        self.assertEqual(offers["hyperdrive"]["cooldown_hours"], 36)
        for item_id, offer in offers.items():
            self.assertIsNotNone(offer["cooldown_hours"], item_id)

    def test_warm_up_turns_over_fast(self):
        self._use_up_warm_up()
        with self._at(2026, 3, 2, 20):
            self.assertEqual(
                self.client.get("/api/bits/").data["buff_cooldowns"]["warm_up"],
                datetime(2026, 3, 2, 21, tzinfo=dt_timezone.utc),
            )
            self.assertEqual(self._buy("warm_up").status_code, 400)
        with self._at(2026, 3, 2, 21, 1):
            self.assertEqual(self._buy("warm_up").status_code, 201)

    def test_a_wish_that_stops_the_guard_is_visible_in_the_state(self):
        with self._at(2026, 3, 2, 12):
            star = self.client.get("/api/bits/").data["starlight"]
        for key in ("stars", "cost", "guard_on", "uses"):
            self.assertIn(key, star)
        self.assertNotIn("dawn", star["uses"])

    def test_another_buff_can_run_while_one_rests(self):
        self._use_up_warm_up()
        with self._at(2026, 3, 2, 16):
            self.assertEqual(self._buy("warm_up").status_code, 400)
            self.assertEqual(self._buy("focus_chip").status_code, 201)
            shop = self.client.get("/api/bits/").data
            self.assertEqual(list(shop["buff_cooldowns"]), ["warm_up"])
            # Still only one at a time.
            self.assertEqual(self._buy("overclock").status_code, 400)

    def test_each_timer_runs_on_its_own(self):
        self._use_up_warm_up()
        with self._at(2026, 3, 2, 16):
            self._buy("overclock")
        with self._at(2026, 3, 2, 17):
            self.client.post("/api/logs/", {"duration_minutes": 30, "topic": ""}, format="json")
            self.client.post("/api/bits/cancel/", {}, format="json")
            cooling = self.client.get("/api/bits/").data["buff_cooldowns"]
            self.assertEqual(cooling["warm_up"], datetime(2026, 3, 2, 21, tzinfo=dt_timezone.utc))
            self.assertEqual(cooling["overclock"], datetime(2026, 3, 3, 5, tzinfo=dt_timezone.utc))

    def test_deep_dive_waits_a_week_and_leaves_the_others_free(self):
        with self._at(2026, 3, 7, 10):
            self.assertEqual(self._buy("deep_dive").status_code, 201)
            self.assertEqual(self.client.post("/api/bits/cancel/", {}, format="json").status_code, 200)
        # Cancelled unused, so no rest: use it for real instead.
        with self._at(2026, 3, 7, 11):
            self.assertEqual(self._buy("deep_dive").status_code, 201)
        for hour in (14, 18, 22):
            with self._at(2026, 3, 7, hour):
                self.client.post("/api/logs/", {"duration_minutes": 240, "topic": ""}, format="json")
        with self._at(2026, 3, 8, 4):
            self.client.post("/api/logs/", {"duration_minutes": 240, "topic": ""}, format="json")
            self.assertEqual(self._buy("deep_dive").status_code, 400)
            self.assertEqual(self._buy("weekend_surge").status_code, 201)
        with self._at(2026, 3, 14, 12):
            self.assertIn("deep_dive", self.client.get("/api/bits/").data["buff_cooldowns"])
        with self._at(2026, 3, 15, 5):
            self.assertNotIn("deep_dive", self.client.get("/api/bits/").data["buff_cooldowns"])

    def test_a_crate_and_what_it_opened_both_rest(self):
        with self._at(2026, 3, 2, 10), mock.patch("tracker.economy.roll_crate", return_value="warm_up"):
            self.assertEqual(self._buy("mystery_crate").status_code, 201)
        self._five_hours()
        with self._at(2026, 3, 2, 15):
            cooling = self.client.get("/api/bits/").data["buff_cooldowns"]
            self.assertEqual(cooling["warm_up"], datetime(2026, 3, 2, 21, tzinfo=dt_timezone.utc))
            self.assertEqual(cooling["mystery_crate"], datetime(2026, 3, 3, 5, tzinfo=dt_timezone.utc))
            self.assertEqual(self._buy("mystery_crate").status_code, 400)
            self.assertEqual(self._buy("focus_chip").status_code, 201)

    def _old_row(self, item_id, ended_hours_ago, now):
        return BitPurchase.objects.create(
            user=self.user,
            item_id=item_id,
            price=BUFFS[item_id]["price"],
            expires_at=now - timedelta(hours=ended_hours_ago),
        )

    def _left(self, now):
        with mock.patch("django.utils.timezone.now", return_value=now):
            cooling = self.client.get("/api/bits/").data["buff_cooldowns"]
        return (max(cooling.values()) - now).total_seconds() / 3600 if cooling else 0

    def test_an_old_buff_gets_the_shorter_wait_at_once(self):
        now = datetime(2026, 11, 10, 12, tzinfo=dt_timezone.utc)
        self._old_row("warm_up", 2, now)
        self.assertEqual(self._left(now), 4)

    def test_hyperdrive_bought_now_rests_its_full_36_hours(self):
        with self._at(2026, 3, 2, 10):
            self.assertEqual(self._buy("hyperdrive").status_code, 201)
        with self._at(2026, 3, 2, 11):
            self.client.post("/api/logs/", {"duration_minutes": 30, "topic": ""}, format="json")
        with self._at(2026, 3, 2, 11, 30):
            self.client.post("/api/bits/cancel/", {}, format="json")
        self.assertEqual(self._left(datetime(2026, 3, 2, 12, 30, tzinfo=dt_timezone.utc)), 35)

    def test_a_backup_keeps_the_wait(self):
        with self._at(2026, 3, 2, 10):
            self._buy("hyperdrive")
        with self._at(2026, 3, 2, 11):
            self.client.post("/api/logs/", {"duration_minutes": 30, "topic": ""}, format="json")
        with self._at(2026, 3, 2, 11, 30):
            self.client.post("/api/bits/cancel/", {}, format="json")
            economy = json.loads(json.dumps(self.client.get("/api/logs/export-economy/").data, default=str))
            logs = [
                {"date": str(l.date), "durationMinutes": l.duration_minutes, "createdAt": l.created_at.isoformat()}
                for l in StudyLog.objects.filter(user=self.user)
            ]
            self.client.delete("/api/logs/clear-all/")
            self.assertEqual(self.client.post("/api/logs/import-backup/", {"logs": logs, "economy": economy}, format="json").status_code, 201)
        self.assertEqual(self._left(datetime(2026, 3, 2, 12, 30, tzinfo=dt_timezone.utc)), 35)


class TradeTests(APITestCase):
    """The TRADE tab (trade.py): prices, orders, the ledger and backups."""

    NOW = datetime(2026, 11, 4, 12, 3, tzinfo=dt_timezone.utc)

    def setUp(self):
        self.user = User.objects.create_user(
            username="trader", email="trader@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        self.cat = Category.objects.create(user=self.user, code="AA", name="A")

    def _at(self, moment=None):
        return mock.patch("django.utils.timezone.now", return_value=moment or self.NOW)

    def _study(self, minutes=6000, day=date(2026, 10, 1)):
        return StudyLog.objects.create(
            user=self.user, category=self.cat, duration_minutes=minutes, date=day
        )

    def _order(self, **body):
        return self.client.post("/api/bits/trade/", body, format="json")

    def _balance(self):
        return self.client.get("/api/bits/").data["bits"]["balance"]

    def test_the_future_never_leaves_the_server(self):
        with self._at():
            ensure = trade.market(self.NOW)
            data = self.client.get("/api/bits/trade/").data
        today = self.NOW.date()
        tick = (12 * 3600 + 3 * 60) // trade.TICK_SECONDS
        for asset in data["assets"]:
            self.assertEqual(len(asset["ticks"]), trade.TICKS_PER_DAY + 1)
            self.assertEqual(asset["ticks"][-1], asset["price"])
            self.assertEqual(asset["ticks"][0], asset["day_ago"])
            # Today's later ticks stay on the server.
            row = MarketDay.objects.get(asset=asset["id"], day=today)
            prev = MarketDay.objects.get(asset=asset["id"], day=today - timedelta(days=1))
            path = [float(f"{p:.6g}") for p in trade.day_path(asset["id"], today, prev.close, row)]
            self.assertEqual(asset["ticks"][-(tick + 1):], path[: tick + 1])
            self.assertTrue(all(day < today.isoformat() for day, _ in asset["closes"]))
            close = MarketDay.objects.get(asset=asset["id"], day=today).close
            self.assertNotEqual(asset["price"], float(f"{close:.6g}"))
            self.assertNotIn("state", asset)
            self.assertNotIn("regime", asset)
        self.assertEqual(set(ensure), set(trade.ASSETS))

    def test_the_demo_snapshot_shows_the_packages_on_sale(self):
        path = Path(settings.BASE_DIR).parent / "frontend" / "public" / "demo" / "snapshot.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        state = data["/bits/trade/"]
        self.assertEqual([a["id"] for a in state["assets"]], list(trade.ASSETS))
        self.assertTrue(all(o["asset"] in trade.ASSETS for o in state["orders"]))
        self.assertEqual(data["/bits/"]["bits"]["trade"], sum(o["bits"] for o in state["orders"]))
        self.assertEqual(state["totals"]["invested"], sum(a["position"]["basis"] for a in state["assets"]))

    def test_fifteen_packages_in_five_sectors_each_with_its_way_of_moving(self):
        self.assertEqual(len(trade.ASSETS), 15)
        sectors = {spec["sector"] for spec in trade.ASSETS.values()}
        self.assertEqual(sectors, set(trade.SECTORS))
        # The packages people may already hold keep their ids.
        for kept in ("global_index", "tech_titans", "bio_venture", "quantum_coin"):
            self.assertIn(kept, trade.ASSETS)
        trade.ensure_market(self.NOW.date())
        for asset, spec in trade.ASSETS.items():
            with self.subTest(asset=asset):
                rows = list(MarketDay.objects.filter(asset=asset).order_by("day"))
                self.assertGreater(len(rows), 90)
                self.assertTrue(all(0 < row.close < 1e9 for row in rows))
                if spec["model"] == "cycle":
                    self.assertTrue(all({"phase", "period", "swing"} <= set(row.state) for row in rows))
                if spec["model"] == "momentum":
                    self.assertTrue(all(row.state["regime"] in ("bull", "bear") for row in rows))

    def test_sector_heat_moves_money_between_sectors_and_is_the_same_every_time(self):
        day = self.NOW.date()
        first = [trade._sector_heat(sector, day) for sector in trade._ROTATING]
        trade._SPELLS.clear()
        self.assertEqual(first, [trade._sector_heat(sector, day) for sector in trade._ROTATING])
        # Mostly relative: what one sector gains another gives up.
        raw = sum(trade._raw_heat(sector, day) for sector in trade._ROTATING)
        self.assertLess(abs(sum(first)), abs(raw) + 1e-12)
        self.assertEqual(trade._raw_heat("semis", trade.MARKET_EPOCH - timedelta(days=1)), 0.0)

    def test_the_day_chart_is_a_rolling_24_hours_at_any_hour(self):
        just_after_the_change = datetime(2026, 11, 5, 0, 2, tzinfo=dt_timezone.utc)
        just_before = datetime(2026, 11, 4, 23, 58, tzinfo=dt_timezone.utc)
        earlier = trade.market(just_before)
        later = trade.market(just_after_the_change)
        for asset in trade.ASSETS:
            self.assertEqual(len(earlier[asset]["ticks"]), trade.TICKS_PER_DAY + 1)
            self.assertEqual(len(later[asset]["ticks"]), trade.TICKS_PER_DAY + 1)
            # One tick on, across the market day's change: the window just slides.
            self.assertEqual(later[asset]["ticks"][:-1], earlier[asset]["ticks"][1:])
            # The new day opens on the close before it.
            close = MarketDay.objects.get(asset=asset, day=date(2026, 11, 4)).close
            self.assertAlmostEqual(later[asset]["ticks"][-1], close)

    def test_news_waits_for_its_tick(self):
        with self._at():
            trade.ensure_market(self.NOW.date())
        row = MarketDay.objects.get(asset="bio_venture", day=self.NOW.date())
        row.state = {**row.state, "event": {"tick": 100, "jump": 0.2, "headline": "LATER TODAY"}}
        row.save()
        trade._path.cache_clear()
        early = datetime(2026, 11, 4, 1, 0, tzinfo=dt_timezone.utc)
        headlines = [n["headline"] for n in trade.market(early)["bio_venture"]["news"]]
        self.assertNotIn("LATER TODAY", headlines)
        headlines = [n["headline"] for n in trade.market(self.NOW)["bio_venture"]["news"]]
        self.assertIn("LATER TODAY", headlines)

    def test_the_table_regenerates_the_same_prices(self):
        trade.ensure_market(self.NOW.date())
        before = list(MarketDay.objects.order_by("asset", "day").values_list("asset", "day", "close"))
        MarketDay.objects.all().delete()
        trade.ensure_market(self.NOW.date())
        after = list(MarketDay.objects.order_by("asset", "day").values_list("asset", "day", "close"))
        self.assertEqual(before, after)

    def test_buying_waits_for_the_unlock(self):
        self._study(trade.UNLOCK_MINUTES - 1)
        with self._at():
            res = self._order(asset="global_index", side="buy", amount=100)
            self.assertEqual(res.status_code, 400)
            self.assertFalse(self.client.get("/api/bits/trade/").data["unlocked"])

    def test_a_position_can_still_be_sold_after_logs_are_deleted(self):
        log = self._study()
        with self._at():
            self.assertEqual(self._order(asset="global_index", side="buy", amount=100).status_code, 201)
            log.delete()
            res = self._order(asset="global_index", side="sell", units="all")
        self.assertEqual(res.status_code, 201, res.data)

    def test_a_buy_takes_the_whole_amount_and_records_its_fee(self):
        self._study()
        with self._at():
            before = self._balance()
            res = self._order(asset="tech_titans", side="buy", amount=1000)
            self.assertEqual(res.status_code, 201, res.data)
            self.assertEqual(self._balance(), before - 1000)
            self.assertEqual(res.data["shop"]["bits"]["balance"], before - 1000)
        order = TradeOrder.objects.get(user=self.user)
        self.assertEqual((order.bits, order.basis, order.fee), (-1000, 1000, 5))
        expected = (1000 - 5) * trade.UNIT / order.price
        self.assertEqual(order.units, int(expected))

    def test_selling_at_a_gain_pays_fee_and_tax_and_at_a_loss_no_tax(self):
        self._study()
        with self._at():
            self._order(asset="global_index", side="buy", amount=1000)
        units = TradeOrder.objects.get(user=self.user).units
        for factor, taxed in ((2.0, True), (0.5, False)):
            with self.subTest(factor=factor), self._at(), mock.patch(
                "tracker.trade.price_now", return_value=factor * 1000 * trade.UNIT / units
            ):
                TradeOrder.objects.filter(kind="sell").delete()
                res = self._order(asset="global_index", side="sell", units="all")
                self.assertEqual(res.status_code, 201, res.data)
                sale = TradeOrder.objects.get(kind="sell")
                gross = trade.value_of(units, sale.price)
                self.assertEqual(sale.fee, trade.fee_for(gross, 20))
                self.assertEqual(sale.basis, -1000)
                gain = gross - sale.fee - 1000
                self.assertEqual(sale.tax, max(0, gain) // 5)
                self.assertEqual(sale.tax > 0, taxed)
                self.assertEqual(sale.bits, gross - sale.fee - sale.tax)

    def test_partial_sale_moves_its_share_of_the_principal(self):
        self._study()
        with self._at():
            self._order(asset="global_index", side="buy", amount=1000)
            units = TradeOrder.objects.get(user=self.user).units
            self._order(asset="global_index", side="sell", units=units // 2)
            self.assertEqual(trade.positions(self.user)["global_index"][1], 500)
            # More than is held just sells what is held.
            self._order(asset="global_index", side="sell", units=units * 10)
            self.assertNotIn("global_index", trade.positions(self.user))

    def test_the_cap_counts_principal_only(self):
        self._study(60000)
        spec = trade.ASSETS["quantum_coin"]
        with self._at():
            self.assertEqual(self._order(asset="quantum_coin", side="buy", amount=spec["cap"]).status_code, 201)
            res = self._order(asset="quantum_coin", side="buy", amount=10)
            self.assertEqual(res.status_code, 400)
            self.assertIn("0 left", res.data["detail"])
            self._order(asset="quantum_coin", side="sell", units="all")
            self.assertEqual(self._order(asset="quantum_coin", side="buy", amount=10).status_code, 201)

    def test_bad_orders_are_refused(self):
        self._study()
        before = TradeOrder.objects.count()
        with self._at():
            for body in (
                {"asset": "nope", "side": "buy", "amount": 100},
                {"asset": "global_index", "side": "hold", "amount": 100},
                {"asset": "global_index", "side": "buy", "amount": 5},
                {"asset": "global_index", "side": "buy", "amount": 10.5},
                {"asset": "global_index", "side": "buy", "amount": True},
                {"asset": "global_index", "side": "buy", "amount": 99999999},
                {"asset": "global_index", "side": "buy", "amount": 1000000},
                {"asset": "global_index", "side": "sell", "units": "all"},
                {"asset": ["global_index"], "side": "buy", "amount": 100},
            ):
                with self.subTest(body=body):
                    self.assertEqual(self._order(**body).status_code, 400)
        self.assertEqual(TradeOrder.objects.count(), before)

    def test_summary_and_reset(self):
        self._study()
        with self._at():
            base = self._balance()
            self._order(asset="global_index", side="buy", amount=300)
            summary = self.client.get("/api/bits/").data["bits"]
            self.assertEqual(summary["trade"], -300)
            self.assertEqual(summary["balance"], base - 300)
            self.client.post("/api/bits/reset/", {}, format="json")
            self.assertEqual(self._balance(), base)
        self.assertFalse(TradeOrder.objects.filter(user=self.user).exists())

    def test_clearing_the_logs_clears_the_positions(self):
        self._study()
        with self._at():
            self._order(asset="global_index", side="buy", amount=300)
            self.assertEqual(self.client.delete("/api/logs/clear-all/").status_code, 200)
            self.assertEqual(self._balance(), 0)
        self.assertFalse(TradeOrder.objects.filter(user=self.user).exists())

    def test_a_backup_brings_the_trades_back_once(self):
        self._study()
        day_one = datetime(2026, 11, 1, 10, 0, tzinfo=dt_timezone.utc)
        with self._at(day_one):
            self._order(asset="tech_titans", side="buy", amount=2000)
        with self._at():
            self._order(asset="global_index", side="buy", amount=500)
            self._order(asset="global_index", side="sell", units="all")
            economy = json.loads(json.dumps(self.client.get("/api/logs/export-economy/").data))
            before = self._balance()
            rows = sorted(
                TradeOrder.objects.values_list("asset", "kind", "units", "bits", "basis", "created_at")
            )
            self.assertEqual(len(rows), 3)
            TradeOrder.objects.all().delete()
            restore_economy(self.user, economy, {})
            self.assertEqual(sorted(TradeOrder.objects.values_list("asset", "kind", "units", "bits", "basis", "created_at")), rows)
            self.assertEqual(self._balance(), before)
            restore_economy(self.user, economy, {})
            self.assertEqual(TradeOrder.objects.count(), 3)

    def test_a_backup_cannot_oversell_or_flip_signs(self):
        stamp = "2026-10-01T00:00:00+00:00"
        later = "2026-10-02T00:00:00+00:00"
        restore_economy(
            self.user,
            {
                "trades": [
                    {"asset": "global_index", "kind": "buy", "units": 5, "price": 1000.0, "bits": 100, "basis": 100, "created_at": stamp},
                    {"asset": "global_index", "kind": "sell", "units": 500, "price": 1000.0, "bits": 99, "basis": 100, "created_at": later},
                    {"asset": "nope", "kind": "buy", "units": 5, "price": 1.0, "bits": 100, "created_at": stamp},
                    {"asset": "tech_titans", "kind": "dividend", "bits": 5, "created_at": stamp},
                    {"asset": "tech_titans", "kind": "mint", "bits": 5, "created_at": stamp},
                    "junk",
                ]
            },
            {},
        )
        order = TradeOrder.objects.get()
        self.assertEqual((order.kind, order.units, order.bits, order.basis), ("buy", 5, -100, 100))


@without_festival_pass
class BlessingTests(APITestCase):
    """BLESSINGS (blessings.py): opened by hours, bought with BITS, one worn, attuning, a bonus per log."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="blessed", email="blessed@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "UTC"})
        self.cat = Category.objects.create(user=self.user, code="AA", name="A")
        self.other = Category.objects.create(user=self.user, code="BB", name="B")

    def _at(self, *args):
        return mock.patch("django.utils.timezone.now", return_value=datetime(*args, tzinfo=dt_timezone.utc))

    def _hours(self, hours, day=date(2026, 1, 1), category=None):
        StudyLog.objects.create(user=self.user, category=category or self.cat, duration_minutes=hours * 60, date=day)

    def _wear(self, blessing_id):
        return self.client.post("/api/bits/blessing/", {"id": blessing_id}, format="json")

    def _own(self, *ids):
        """Unlocked (for nothing)."""
        for blessing_id in ids:
            BitPurchase.objects.create(user=self.user, item_id=blessings.UNLOCK_PREFIX + blessing_id, price=0)

    def _attuned(self, blessing_id):
        """Worn at full strength (put on long ago)."""
        UserProfile.objects.filter(user=self.user).update(
            blessing=blessing_id, blessing_since=datetime(2020, 1, 1, tzinfo=dt_timezone.utc)
        )

    def _commit(self, minutes, day="2026-03-04", category=None):
        res = self.client.post(
            "/api/logs/",
            {"category": (category or self.cat).id, "duration_minutes": minutes, "date": day, "topic": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        return StudyLog.objects.get(pk=res.data["id"])

    def test_the_hours_open_it_unlock_pays_once_and_wear_pays_each_time(self):
        self._hours(9)
        with self._at(2026, 3, 4, 12):
            state = self.client.get("/api/bits/").data["blessings"]
            self.assertEqual(state["hours"], 9)
            self.assertFalse(any(b["open"] or b["unlocked"] for b in state["items"]))
            unlock = lambda b: self.client.post("/api/bits/blessing/", {"unlock": b}, format="json")
            self.assertEqual(unlock("steady").status_code, 400)  # sealed until 10 h
            self._hours(41)  # 50 hours: 5,000 BITS
            self.assertEqual(self._wear("steady").status_code, 400)  # open, not unlocked
            before = self.client.get("/api/bits/").data["bits"]["balance"]
            res = unlock("steady")
            self.assertEqual(res.status_code, 200, res.data)
            item = next(b for b in res.data["blessings"]["items"] if b["id"] == "steady")
            self.assertEqual((item["unlocked"], item["unlock_price"], item["price"]), (True, 2_400, 100))
            self.assertEqual(res.data["bits"]["balance"], before - 2_400)
            self.assertEqual(unlock("steady").status_code, 400)  # once
            self.assertIsNone(res.data["blessings"]["worn"])  # unlocking doesn't put it on
            res = self._wear("steady")
            self.assertEqual(res.status_code, 200, res.data)
            self.assertEqual(res.data["bits"]["balance"], before - 2_500)
            self.assertEqual(res.data["blessings"]["worn"], "steady")
            res = self._wear("steady")  # already on: nothing more to pay
            self.assertEqual(res.data["bits"]["balance"], before - 2_500)
            res = self._wear("")
            self.assertIsNone(res.data["blessings"]["worn"])
            item = next(b for b in res.data["blessings"]["items"] if b["id"] == "steady")
            self.assertTrue(item["cooling_until"].startswith("2026-03-05T12:00"))  # C: a day
            res = self._wear("steady")
            self.assertEqual(res.status_code, 400)
            self.assertIn("resting", res.data["detail"])
        with self._at(2026, 3, 5, 12, 1):
            res = self._wear("steady")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data["bits"]["balance"], before - 2_600)  # the wear again, not the unlock

    def test_not_enough_bits(self):
        self._hours(100)  # 10,000 BITS
        self._own("steady")
        with self._at(2026, 3, 4, 12):
            BitPurchase.objects.create(user=self.user, item_id="test-spend", price=9_950)
            res = self._wear("steady")  # 100 > 50 left
            self.assertEqual(res.status_code, 400)
            self.assertIn("Not enough", res.data["detail"])
            self.assertIsNone(self.client.get("/api/bits/").data["blessings"]["worn"])

    def test_a_worn_blessing_pays_on_each_new_log_and_counts_in_the_balance(self):
        self._hours(20)
        self._own("steady")
        with self._at(2026, 3, 4, 12):
            self._attuned("steady")
            before = self.client.get("/api/bits/").data["bits"]["balance"]
            log = self._commit(100)
            self.assertEqual((log.blessing, log.blessing_bits, log.blessing_pct), ("steady", 7, 100))
            self.assertEqual(self.client.get("/api/bits/").data["bits"]["balance"], before + 166 + 7)
            self.assertEqual(self.client.get(f"/api/logs/{log.id}/").data["blessing_bits"], 7)

    def test_attunement_starts_at_40_and_grows_10_a_day(self):
        self._hours(20)
        self._own("steady")
        with self._at(2026, 3, 4, 12):
            self.assertEqual(self._wear("steady").status_code, 200)
            state = self.client.get("/api/bits/").data["blessings"]
            self.assertEqual(state["attunement"], 40)
            self.assertTrue(state["attuned_at"].startswith("2026-03-10T12:00"))
            self.assertEqual(self._commit(600).blessing_bits, 16)  # 4% of 1,000 at 40%
        with self._at(2026, 3, 6, 13):
            self.assertEqual(self.client.get("/api/bits/").data["blessings"]["attunement"], 60)
            self.assertEqual(self._wear("steady").status_code, 200)  # the same one again: no restart
            self.assertEqual(self.client.get("/api/bits/").data["blessings"]["attunement"], 60)
        with self._at(2026, 3, 20, 12):
            state = self.client.get("/api/bits/").data["blessings"]
            self.assertEqual((state["attunement"], state["attuned_at"]), (100, None))

    def test_changing_starts_the_new_one_over(self):
        self._hours(60)
        self._own("steady", "grace")
        with self._at(2026, 3, 4, 12):
            self._attuned("steady")
            self.assertEqual(self._wear("grace").status_code, 200)
            self.assertEqual(self.client.get("/api/bits/").data["blessings"]["attunement"], 40)
            self.assertEqual(self._wear("").status_code, 200)
            self.assertIsNone(self.client.get("/api/bits/").data["blessings"]["worn"])

    def test_grace_rounds_the_minutes_up(self):
        self._hours(60)
        self._own("grace")
        with self._at(2026, 3, 4, 12):
            self._attuned("grace")
            self.assertEqual(self._commit(52).blessing_bits, 91 - 86)
            self.assertEqual(self._commit(55).blessing_bits, 0)
            self.assertEqual(self._commit(8).blessing_bits, 0)  # under 10 minutes
            self.assertEqual(self._commit(12).blessing_bits, 5)  # the third of the day
            self.assertEqual(self._commit(12).blessing_bits, 5)  # the fourth
            self.assertEqual(self._commit(12).blessing_bits, 0)  # four a day

    def test_first_light_only_on_the_days_first_log_of_45_minutes(self):
        self._hours(100)
        self._own("first_light")
        with self._at(2026, 3, 4, 12):
            self._attuned("first_light")
            self.assertEqual(self._commit(45).blessing_bits, 15)
            self.assertEqual(self._commit(45).blessing_bits, 0)
            self.assertEqual(self._commit(40, day="2026-03-03").blessing_bits, 0)  # too short
            self.assertEqual(self._commit(60, day="2026-03-03").blessing_bits, 0)  # not the first

    def test_conditions(self):
        self._hours(5000, day=date(2026, 1, 1))
        self._own(*blessings.BLESSINGS)
        cases = [
            ("marathon", 60, "2026-03-04", 0),
            ("marathon", 120, "2026-03-04", 16),
            ("marathon", 180, "2026-03-04", 42),
            ("sprinter", 30, "2026-03-04", 8),
            ("sprinter", 45, "2026-03-04", 0),
            ("sprinter", 5, "2026-03-04", 0),
            ("sabbath", 60, "2026-03-07", 15),  # a Saturday
            ("sabbath", 60, "2026-03-04", 0),
        ]
        for i, (blessing_id, minutes, day, expected) in enumerate(cases):
            with self.subTest(blessing=blessing_id, minutes=minutes), self._at(2026, 3, 10 + i, 12):
                self._attuned(blessing_id)
                self.assertEqual(self._commit(minutes, day=day).blessing_bits, expected)

    def test_sprinter_pays_on_the_first_six_short_logs_a_day(self):
        self._hours(250)
        self._own("sprinter")
        with self._at(2026, 3, 4, 12):
            self._attuned("sprinter")
            paid = [self._commit(30).blessing_bits for _ in range(7)]
            self.assertEqual(paid, [8, 8, 8, 8, 8, 8, 0])

    def test_hearth_grows_with_the_streak_before_the_day(self):
        self._hours(750, day=date(2025, 1, 1))
        self._own("hearth")
        with self._at(2026, 3, 30, 12):
            self._attuned("hearth")
            self.assertEqual(self._commit(60, day="2026-03-04").blessing_bits, 0)  # nothing on the 3rd
            self.assertEqual(self._commit(60, day="2026-03-05").blessing_bits, 1)  # the 4th
            self.assertEqual(self._commit(60, day="2026-03-06").blessing_bits, 2)
            for d in range(7, 16):
                self._hours(1, day=date(2026, 3, d))
            self.assertEqual(self._commit(100, day="2026-03-16").blessing_bits, 12)  # 12 days: capped at 7%
            StudyLog.objects.create(user=self.user, category=self.cat, duration_minutes=30, date=date(2026, 3, 17))
            # A day under an hour breaks the streak.
            self.assertEqual(self._commit(100, day="2026-03-18").blessing_bits, 0)

    def test_homecoming_and_tenacity_read_the_other_logs(self):
        self._hours(5000, day=date(2026, 1, 1), category=self.other)
        self._own("homecoming", "tenacity")
        with self._at(2026, 3, 20, 12):
            self._attuned("homecoming")
            # BB was last logged on Jan 1: more than three days back.
            self.assertEqual(self._commit(60, day="2026-03-06", category=self.other).blessing_bits, 25)
            self.assertEqual(self._commit(60, day="2026-03-07", category=self.other).blessing_bits, 0)
            self.assertEqual(self._commit(60, day="2026-03-08").blessing_bits, 0)  # AA: never before
            self._attuned("tenacity")
            got = [self._commit(m, day="2026-03-09").blessing_bits for m in (60, 10, 60, 60, 60, 60)]
            self.assertEqual(got, [0, 0, 0, 6, 10, 15])  # the 10-minute one doesn't count

    def test_ascendants_tide_is_secret_per_day_and_the_same_for_the_day(self):
        self._hours(5000)
        self._own("ascendant")
        tides = {blessings.tide(self.user.id, date(2026, 3, d), 18) for d in range(1, 29)}
        self.assertTrue(tides <= set(range(19)) and len(tides) > 4)
        with self._at(2026, 3, 20, 12):
            self._attuned("ascendant")
            first, second = self._commit(600, day="2026-03-05"), self._commit(600, day="2026-03-05")
            expected = blessings.tide(self.user.id, date(2026, 3, 5), 18) * 10
            self.assertEqual(first.blessing_bits, min(120, expected))
            self.assertEqual(first.blessing_bits, second.blessing_bits)
            self.assertEqual(self._commit(40, day="2026-03-05").blessing_bits, 0)  # under 45 minutes

    def test_homecoming_pays_the_first_log_back_at_most_twice_a_day(self):
        cats = [Category.objects.create(user=self.user, code=f"C{i}", name=f"C{i}") for i in range(3)]
        for cat in cats:
            self._hours(400, day=date(2026, 1, 1), category=cat)
        self._own("homecoming")
        with self._at(2026, 3, 20, 12):
            self._attuned("homecoming")
            got = [self._commit(60, day="2026-03-06", category=c).blessing_bits for c in (cats[0], cats[0], cats[1], cats[2])]
            self.assertEqual(got, [25, 0, 25, 0])  # once per subject, twice a day
            self.assertEqual(self._commit(20, day="2026-03-10", category=cats[2]).blessing_bits, 0)  # under 30 minutes

    def test_still_water_and_resonance_read_the_buff(self):
        self._hours(1000)
        self._own("still_water", "resonance")
        with self._at(2026, 3, 4, 12):
            self._attuned("still_water")
            self.assertEqual(self._commit(60).blessing_bits, 12)
            self.assertEqual(self._commit(10).blessing_bits, 0)  # under 15 minutes
            self.assertIn(self.client.post("/api/bits/buy/", {"item_id": "overclock"}, format="json").status_code, (200, 201))
            self.assertEqual(self._commit(60).blessing_bits, 0)  # a buff paid on it
            self._attuned("resonance")
            log = self._commit(120)
            self.assertGreater(log.bonus_bits, 150)
            self.assertEqual(log.blessing_bits, round(log.bonus_bits * 0.15))  # 15% of what the buff paid
        with self._at(2026, 3, 9, 12):
            self.assertEqual(self._commit(60).blessing_bits, 0)  # no buff, nothing to ring with

    def test_constellation_pays_with_the_worn_charms_stars(self):
        self._hours(2500, day=date(2026, 1, 1))
        self._own("constellation")
        for d in range(1, 9):
            StudyLog.objects.create(
                user=self.user, category=self.cat, duration_minutes=30, date=date(2026, 3, d),
            )
        for d in range(1, 9):
            StudyLog.objects.filter(user=self.user, date=date(2026, 3, d)).update(
                created_at=datetime(2026, 3, d, 12, tzinfo=dt_timezone.utc)
            )
        UserProfile.objects.filter(user=self.user).update(
            charm="astra", charm_log=[{"at": "2020-01-01T00:00:00+00:00", "charm": "astra"}]
        )
        with self._at(2026, 3, 9, 12):
            self._attuned("constellation")
            stars = charms.star_count(self.user, "astra")
            self.assertGreater(stars, 5)
            # Today lights one more as the day ends.
            self.assertEqual(self._commit(600, day="2026-03-09").blessing_bits, min(120, (stars + 1) * 10))
            self.assertEqual(self._commit(20, day="2026-03-09").blessing_bits, 0)  # under 30 minutes

    def test_ranks_and_affinities_are_shown(self):
        with self._at(2026, 3, 4, 12):
            items = {b["id"]: b for b in self.client.get("/api/bits/").data["blessings"]["items"]}
            self.assertEqual((items["steady"]["rank"], items["resonance"]["affinity"]), ("C", "BUFFED"))
            self.assertEqual({b["rank"] for b in items.values()}, {"C", "B", "A", "S"})

    def test_editing_the_minutes_works_the_bonus_out_again_as_committed(self):
        self._hours(5000)
        self._own("marathon", "steady")
        with self._at(2026, 3, 4, 12):
            self.assertEqual(self._wear("marathon").status_code, 200)  # 40%
            log = self._commit(60)
            self.assertEqual((log.blessing_bits, log.blessing_pct), (0, 40))
            self._attuned("steady")
            res = self.client.patch(f"/api/logs/{log.id}/", {"duration_minutes": 180}, format="json")
            self.assertEqual(res.status_code, 200, res.data)
            log.refresh_from_db()
            self.assertEqual((log.blessing, log.blessing_bits), ("marathon", 17))  # 42 at 40%

    def test_a_bits_reset_takes_the_blessings_and_their_bonuses(self):
        self._hours(20)
        self._own("steady")
        with self._at(2026, 3, 4, 12):
            self._wear("steady")
            self._commit(600)
            res = self.client.post("/api/bits/reset/", {}, format="json")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(StudyLog.objects.filter(user=self.user, blessing_bits__gt=0).count(), 0)
            self.assertIsNone(res.data["blessings"]["worn"])
            self.assertFalse(any(b["cooling_until"] or b["unlocked"] for b in res.data["blessings"]["items"]))
            self.assertEqual(res.data["blessings"]["earned"], 0)

    def test_a_backup_brings_the_bonus_and_the_purchase_back(self):
        self._hours(20)
        self._own("steady")
        with self._at(2026, 3, 4, 12):
            self._wear("steady")
            log = self._commit(60)
            entry = {
                "date": "2026-03-04",
                "durationMinutes": 60,
                "categoryCode": "AA",
                "createdAt": log.created_at.isoformat(),
                "blessing": "steady",
                "blessingBits": 2,
            }
            StudyLog.objects.filter(pk=log.pk).delete()
            economy = self.client.get("/api/logs/export-economy/").data
            payload = json.loads(json.dumps({"logs": [entry], "economy": economy}, default=str))
            res = self.client.post("/api/logs/import-backup/", payload, format="json")
            self.assertEqual(res.status_code, 201, res.data)
            restored = StudyLog.objects.get(user=self.user, duration_minutes=60)
            self.assertEqual((restored.blessing, restored.blessing_bits), ("steady", 2))
            BitPurchase.objects.filter(user=self.user).delete()
            res = self.client.post("/api/logs/import-backup/", payload, format="json")
            self.assertTrue(BitPurchase.objects.filter(user=self.user, item_id="blessing:steady").exists())


class CharmShieldBankTests(APITestCase):
    """CHARMS (charms.py), SHIELDs against the raids (attacks.py), TYPBOX BANK (bank.py)."""

    def setUp(self):
        for name, value in (("active_on", None), ("is_active", False)):
            patcher = mock.patch(f"tracker.festivals.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tokyo = ZoneInfo("Asia/Tokyo")
        self.user = User.objects.create_user(
            username="charmer", email="charmer@example.com", password="s3cure-pass-123"
        )
        self.client.force_authenticate(user=self.user)
        UserProfile.objects.update_or_create(user=self.user, defaults={"timezone": "Asia/Tokyo"})
        with self._at(2026, 1, 1):
            StudyLog.objects.create(user=self.user, duration_minutes=60 * 1200, date=date(2026, 1, 1))
        # Every charm unlocked (for nothing); test_charms_start_locked_and_unlock_once covers unlocking.
        for charm in charms.CHARMS:
            BitPurchase.objects.create(user=self.user, item_id=charms.UNLOCK_PREFIX + charm, price=0)

    def _at(self, *args):
        return mock.patch("django.utils.timezone.now", return_value=datetime(*args, tzinfo=self.tokyo))

    def _shop(self):
        return self.client.get("/api/bits/").data

    def _log(self, minutes):
        res = self.client.post("/api/logs/", {"duration_minutes": minutes, "topic": ""}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def _post(self, path, body):
        return self.client.post(f"/api/bits/{path}/", body, format="json")

    def _buy(self, item_id):
        return self._post("buy", {"item_id": item_id})

    def _charm(self, shop, charm):
        return next(c for c in shop["starlight"]["charms"]["charms"] if c["id"] == charm)

    # ---- charms
    def test_charms_start_locked_and_unlock_once(self):
        BitPurchase.objects.filter(user=self.user, item_id__startswith=charms.UNLOCK_PREFIX).delete()
        StudyLog.objects.filter(user=self.user).update(duration_minutes=60 * 600)
        with self._at(2026, 3, 2, 12):
            shop = self._shop()
            self.assertFalse(any(c["unlocked"] for c in shop["starlight"]["charms"]["charms"]))
            res = self._post("charm", {"wear": "astra"})
            self.assertEqual(res.status_code, 400)
            self.assertIn("Unlock ASTRA first", res.data["detail"])
            before = shop["bits"]["balance"]
            self.assertEqual(self._post("charm", {"unlock": "astra"}).status_code, 200)
            self.assertEqual(self._post("charm", {"unlock": "astra"}).status_code, 400)  # once
            res = self._post("charm", {"unlock": "orion"})  # 1,000 hours
            self.assertEqual(res.status_code, 400)
            self.assertIn("1,000 hours", res.data["detail"])
            shop = self._shop()
            self.assertEqual(shop["bits"]["balance"], before - 3_000)
            self.assertIsNone(shop["starlight"]["charms"]["worn"])  # unlocking doesn't put it on
            self.assertEqual(self._post("charm", {"wear": "astra"}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before - 3_150)

    def test_nothing_is_worn_at_the_start_and_wear_pays_each_time(self):
        with self._at(2026, 3, 2, 12):
            star = self._shop()["starlight"]
            # ASTRA's gauge is shown, but nothing is worn: no insurance, no wishes.
            self.assertEqual((star["charm"], star["worn"], star["attuned"], star["stars"]), ("astra", False, False, 1))
            self.assertIsNone(star["charms"]["worn"])
            res = self._post("starlight", {"use": "reroll"})
            self.assertEqual(res.status_code, 400)
            self.assertIn("Wear a charm", res.data["detail"])
            before = self._shop()["bits"]["balance"]
            self.assertEqual(self._post("charm", {"wear": "astra"}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before - 150)
            self.assertEqual(self._post("charm", {"wear": "astra"}).status_code, 200)  # on already: free
            self.assertEqual(self._shop()["bits"]["balance"], before - 150)
            self.assertFalse(self._shop()["starlight"]["attuned"])  # 24 hours to settle in
            self._log(30)
        with self._at(2026, 3, 3, 13):
            star = self._shop()["starlight"]
            self.assertEqual((star["worn"], star["attuned"], star["stars"]), (True, True, 2))
            self.assertEqual(self._post("charm", {"wear": None}).status_code, 200)
            star = self._shop()["starlight"]
            self.assertEqual((star["worn"], star["guard_on"]), (False, False))
            res = self._post("charm", {"wear": "astra"})
            self.assertEqual(res.status_code, 400)  # resting a day
            self.assertIn("resting", res.data["detail"])
            self._log(30)  # not worn: still counted from the logs
        with self._at(2026, 3, 4, 14):
            self.assertEqual(self._shop()["starlight"]["stars"], 3)
            self.assertEqual(self._post("charm", {"wear": "astra"}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before - 300 + 50 + 50)

    def test_wearing_nova_pays_and_it_lights_two_on_a_long_day(self):
        with self._at(2026, 3, 2, 9):
            before = self._shop()["bits"]["balance"]
            self.assertEqual(self._post("charm", {"wear": "nova"}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before - 900)
            self._log(120)
            self.assertEqual(self._shop()["starlight"]["stars"], 2)  # 1/1's long day; today is under 3 hours
            self._log(90)
            shop = self._shop()
            self.assertEqual((shop["starlight"]["charm"], shop["starlight"]["stars"], shop["starlight"]["max"]), ("nova", 4, 12))
            self.assertEqual(self._charm(shop, "astra")["stars"], 2)  # ASTRA counts the same day its own way

    def test_a_charm_needs_its_hours(self):
        BitPurchase.objects.filter(user=self.user, item_id__startswith=charms.UNLOCK_PREFIX).delete()
        StudyLog.objects.filter(user=self.user).update(duration_minutes=60 * 50)
        with self._at(2026, 3, 2, 9):
            res = self._post("charm", {"wear": "nebula"})
            self.assertEqual(res.status_code, 400)
            self.assertIn("300 hours", res.data["detail"])
            self.assertEqual(self._post("charm", {"wear": "nope"}).status_code, 400)
            self.assertEqual(self._post("charm", {"wear": 5}).status_code, 400)

    def test_a_full_astra_raises_a_shield_against_the_boss(self):
        with self._at(2026, 2, 9, 12):
            self._post("charm", {"wear": "astra"})
        for day in range(14):
            with self._at(2026, 2, 10 + day, 12):
                StudyLog.objects.create(user=self.user, duration_minutes=30, date=date(2026, 2, 10 + day))
        with self._at(2026, 3, 2, 12):
            self.assertTrue(self._shop()["starlight"]["shield_on"])
            self._buy("raid_golem")
        with self._at(2026, 3, 3, 13):
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 0)
            self.assertEqual(shop["starlight"]["stars"], 0)  # all 14 spent
            self.assertIsNotNone(shop["defense"]["shield"])
        with self._at(2026, 3, 4, 13):
            self.assertEqual(self._shop()["active_challenge"]["struck"], 0)  # still inside 48h
        with self._at(2026, 3, 4, 19):
            self.assertEqual(self._shop()["active_challenge"]["struck"], 40)  # it held until 18:00

    def test_a_charm_not_worn_raises_no_shield(self):
        for day in range(14):
            with self._at(2026, 2, 10 + day, 12):
                StudyLog.objects.create(user=self.user, duration_minutes=30, date=date(2026, 2, 10 + day))
        with self._at(2026, 3, 2, 12):
            self._post("charm", {"wear": None})
            self._buy("raid_golem")
        with self._at(2026, 3, 3, 13):
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 160)  # four attacks
            self.assertEqual(shop["starlight"]["stars"], 14)

    # ---- wishes (wishes.py): four for each charm
    def _wearing(self, charm, days, minutes):
        """Wears `charm` from 2/9, with `days` days of `minutes` logged before 3/2."""
        with self._at(2026, 2, 9, 12):
            self.assertEqual(self._post("charm", {"wear": charm}).status_code, 200)
        for day in range(days):
            with self._at(2026, 2, 10 + day, 12):
                StudyLog.objects.create(user=self.user, duration_minutes=minutes, date=date(2026, 2, 10 + day))

    def _wish(self, use):
        return self._post("starlight", {"use": use})

    def _no_duty(self):
        patcher = mock.patch("tracker.wishes.duty_weekday", return_value=-1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_each_charm_grants_its_own_wishes(self):
        self._no_duty()
        self._wearing("astra", 14, 30)
        with self._at(2026, 3, 2, 12):
            wishes = self._shop()["starlight"]["wishes"]
            self.assertEqual([w["id"] for w in wishes["list"]], ["reroll", "omen", "starchart", "hush"])
            self.assertEqual(self._wish("veil").status_code, 400)  # NEBULA's
            self.assertEqual(self._wish("nope").status_code, 400)
            BitPurchase.objects.create(user=self.user, item_id="charm:nova", price=0)
            self._post("charm", {"wear": "nova"})
            wishes = self._shop()["starlight"]["wishes"]
            self.assertEqual([w["id"] for w in wishes["list"]], ["supernova", "blaze", "wildfire", "scatter"])
            self.assertEqual(self._wish("reroll").status_code, 400)  # ASTRA's
            self._post("charm", {"wear": None})
            self.assertEqual(self._wish("supernova").status_code, 400)  # nothing worn

    def test_a_charm_keeps_a_hidden_duty_day(self):
        self._wearing("astra", 14, 30)
        with self._at(2026, 3, 2, 12):  # a Monday
            with mock.patch("tracker.wishes.duty_weekday", return_value=0):
                uses = self._shop()["starlight"]["uses"]
                self.assertEqual((uses["reroll"], uses["hush"], uses["festival"]), (1, 3, 4))
                self.assertEqual(self._wish("reroll").status_code, 200)
                self.assertEqual(self._shop()["starlight"]["stars"], 13)
            with mock.patch("tracker.wishes.duty_weekday", return_value=3):
                self.assertEqual(self._shop()["starlight"]["uses"]["reroll"], 2)

    def test_quiet_sky_stops_the_next_attack(self):
        self._no_duty()
        self._wearing("astra", 14, 30)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._wish("hush").status_code, 400)  # no boss yet
            self._buy("raid_golem")
            self.assertEqual(self._wish("hush").status_code, 200)
            self.assertEqual(self._wish("hush").status_code, 400)  # one waiting
            self.assertEqual(self._shop()["starlight"]["wishes"]["running"]["hush"], 1)
        with self._at(2026, 3, 2, 19):
            shop = self._shop()
            self.assertEqual(shop["active_challenge"]["struck"], 0)
            self.assertEqual(shop["defense"]["events"][0]["kind"], "hushed")
            self.assertEqual(shop["starlight"]["stars"], 10)  # no SHIELD: the sky was quiet
        with self._at(2026, 3, 3, 1):
            self.assertEqual(self._shop()["active_challenge"]["struck"], 40)  # 10 stars: no SHIELD

    def test_veil_stops_counters_and_may_swell(self):
        self._no_duty()
        self._wearing("nebula", 14, 30)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            with mock.patch("tracker.wishes._swells", return_value=False):
                self.assertEqual(self._wish("veil").status_code, 200)
        with self._at(2026, 3, 2, 13):
            self.assertEqual(self._log(30)["challenge_hit"]["counter"], 0)
            self.assertEqual(self._log(30)["challenge_hit"]["counter"], 0)
            self.assertEqual(self._log(30)["challenge_hit"]["counter"], 42)
        with self._at(2026, 3, 2, 14):
            with mock.patch("tracker.wishes._swells", return_value=True):
                self.assertTrue(self._wish("veil").data)
            self.assertEqual(self._shop()["starlight"]["wishes"]["running"]["veil"], 3)

    def test_nova_hits_harder_and_blaze_cuts_both_ways(self):
        self._no_duty()
        self._wearing("nova", 6, 180)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            # First, or the first counter raises NOVA's SHIELD with 10 of its 12 stars.
            self.assertEqual(self._wish("supernova").status_code, 200)
            self.assertEqual(self._wish("supernova").status_code, 400)  # one waiting
            hit = self._log(30)["challenge_hit"]
            self.assertEqual((hit["damage"], hit["wishes"]), (60, ["supernova"]))
            self.assertEqual(self._log(30)["challenge_hit"]["damage"], 30)  # spent
            self.assertEqual(self._wish("blaze").status_code, 200)
            hit = self._log(30)["challenge_hit"]
            self.assertEqual((hit["damage"], hit["counter"]), (45, 84))
        with self._at(2026, 3, 3, 1):
            hit = self._log(30)["challenge_hit"]  # past 12h
            self.assertEqual((hit["damage"], hit["counter"]), (30, 42))

    def test_wildfire_flares_on_some_hits(self):
        self._no_duty()
        self._wearing("nova", 6, 180)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            self.assertEqual(self._wish("wildfire").status_code, 200)
            damage = {self._log(30)["challenge_hit"]["damage"] for _ in range(12)}
            self.assertEqual(damage, {30, 60})

    def test_scatter_redeals_only_the_daily_shelves(self):
        self._no_duty()
        self._wearing("nova", 6, 180)
        with self._at(2026, 3, 2, 12):
            before = {(g["tier"], g["every_days"]): g["items"] for g in self.client.get("/api/room/").data["weekly"]["groups"]}
            self.assertEqual(self._wish("scatter").status_code, 200)
            after = {(g["tier"], g["every_days"]): g["items"] for g in self.client.get("/api/room/").data["weekly"]["groups"]}
            for key in before:
                if key[1] == 7:
                    self.assertEqual(before[key], after[key])
            self.assertNotEqual([before[k] for k in before if k[1] <= 2], [after[k] for k in after if k[1] <= 2])

    def test_starchart_shows_next_weeks_big_pieces(self):
        self._no_duty()
        self._wearing("astra", 14, 30)
        with self._at(2026, 3, 2, 12):
            self.assertIsNone(self._shop()["starlight"]["wishes"]["running"]["starchart"])
            self.assertEqual(self._wish("starchart").status_code, 200)
            self.assertEqual(self._wish("starchart").status_code, 400)
            chart = self._shop()["starlight"]["wishes"]["running"]["starchart"]
            self.assertEqual(len(chart["items"]), 3)
        with self._at(2026, 3, 10, 12):
            room = self.client.get("/api/room/").data["weekly"]
            shown = [i for g in room["groups"] if g["every_days"] == 7 for i in g["items"]]
            self.assertEqual(sorted(shown), sorted(chart["items"]))
            self.assertIsNone(self._shop()["starlight"]["wishes"]["running"]["starchart"])

    def test_mist_omen_says_only_whether_it_is_rare(self):
        self._no_duty()
        self._wearing("nebula", 14, 30)
        with self._at(2026, 3, 2, 12):
            with mock.patch("tracker.wishes._swells", return_value=False), mock.patch(
                "tracker.economy.roll_crate", return_value="deep_dive"
            ):
                self.assertEqual(self._wish("mist").status_code, 200)
            light = self._shop()["starlight"]
            self.assertEqual((light["omen"], light["omen_hint"], light["omen_live"]), (None, "rare", True))
            self.assertEqual(self._wish("mist").status_code, 400)  # already spoken

    def test_drift_puts_loan_interest_to_sleep(self):
        self._no_duty()
        self._wearing("nebula", 14, 30)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._post("bank", {"action": "borrow", "plan": "standard", "amount": 10000}).status_code, 200)
            with mock.patch("tracker.wishes._swells", return_value=False):
                self.assertEqual(self._wish("drift").status_code, 200)
            self.assertEqual(self._wish("drift").status_code, 400)
        with self._at(2026, 3, 4, 13):
            self.assertEqual(self._shop()["bank"]["loans"][0]["owed"], 10000)
        with self._at(2026, 3, 6, 13):
            self.assertEqual(self._shop()["bank"]["loans"][0]["owed"], 10100)  # 3/5 and 3/6

    def test_silver_rain_doubles_the_vaults_next_paying_day(self):
        self._no_duty()
        self._wearing("nebula", 14, 30)
        with self._at(2026, 3, 2, 10):
            self.assertEqual(self._post("bank", {"action": "deposit", "amount": 10000}).status_code, 200)
            with mock.patch("tracker.wishes._swells", return_value=False):
                self.assertEqual(self._wish("silver").status_code, 200)
            self.assertEqual(self._wish("silver").status_code, 400)
        with self._at(2026, 3, 3, 10):
            self.assertEqual(self._shop()["bank"]["vault"]["balance"], 10000)  # no study on 3/2
            self._log(60)
        with self._at(2026, 3, 4, 10):
            self.assertEqual(self._shop()["bank"]["vault"]["balance"], 10100)  # 50 doubled
            self.assertEqual(self._wish("silver").status_code, 200)  # that one fell

    def test_a_reset_takes_off_the_charm_and_its_wishes(self):
        self._no_duty()
        self._wearing("nova", 6, 180)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            self.assertEqual(self._wish("blaze").status_code, 200)
            self.assertEqual(self._wish("supernova").status_code, 200)
            self.assertEqual(self.client.post("/api/bits/reset/", {"confirm": "RESET"}, format="json").status_code, 200)
            shop = self._shop()
            self.assertIsNone(shop["starlight"]["charms"]["worn"])
            self.assertIsNone(self._charm(shop, "nova")["cooling_until"])  # the wear went with the reset
            self.assertEqual(shop["starlight"]["wishes"]["list"], [])
            self.assertEqual(UserProfile.objects.get(user=self.user).shields, [])
            self.assertIsNone(shop["defense"]["shield"])
            self.assertIsNone(shop["active_challenge"])

    def test_running_wishes_come_back_with_a_backup(self):
        from .backup import export_economy

        self._no_duty()
        self._wearing("nebula", 14, 30)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_golem")
            with mock.patch("tracker.wishes._swells", return_value=False):
                self.assertEqual(self._wish("veil").status_code, 200)
            saved = export_economy(self.user)
            saved = json.loads(json.dumps(saved, default=str))
            UserProfile.objects.filter(user=self.user).update(shields=[])
            restore_economy(self.user, saved, {})
            self.assertEqual(self._shop()["starlight"]["wishes"]["running"]["veil"], 2)
            # A hand-edited file can't stack wishes or bring back old ones.
            saved["starlight"]["shields"] = [
                *[{"kind": "silver", "from": "2026-03-02T11:00:00+09:00", "mult": 3}] * 30,
                {"kind": "drift", "from": "2025-01-01T00:00:00+09:00", "until": "2025-01-04T00:00:00+09:00"},
                {"kind": "veil", "from": "2026-03-02T11:00:00+09:00", "n": True},
            ]
            UserProfile.objects.filter(user=self.user).update(shields=[])
            restore_economy(self.user, saved, {})
            kinds = [w["kind"] for w in UserProfile.objects.get(user=self.user).shields]
            self.assertEqual(sorted(kinds), ["silver", "veil"])
            self.assertEqual(self._shop()["starlight"]["wishes"]["running"]["veil"], 1)

    # ---- the newer charms and their wishes
    def test_a_charm_not_worn_still_fills_all_the_way(self):
        with self._at(2026, 2, 9, 12):
            BitPurchase.objects.create(user=self.user, item_id="charm:nebula", price=0)
        for day in range(12):
            with self._at(2026, 2, 10 + day, 12):
                StudyLog.objects.create(user=self.user, duration_minutes=30, date=date(2026, 2, 10 + day))
        with self._at(2026, 2, 22, 13):
            shop = self._shop()
            self.assertEqual(self._charm(shop, "nebula")["stars"], 10)  # its whole gauge, never worn
            self.assertEqual(self._charm(shop, "astra")["stars"], 13)  # and 1/1

    def test_polaris_lights_on_two_subjects(self):
        a = Category.objects.create(user=self.user, code="AA", name="A")
        b = Category.objects.create(user=self.user, code="BB", name="B")
        with self._at(2026, 3, 2, 12):
            self._post("charm", {"wear": "polaris"})
            StudyLog.objects.create(user=self.user, category=a, duration_minutes=30, date=date(2026, 3, 2))
            StudyLog.objects.create(user=self.user, category=a, duration_minutes=30, date=date(2026, 3, 2))
            self.assertEqual(self._charm(self._shop(), "polaris")["stars"], 0)
            log = StudyLog.objects.create(user=self.user, category=b, duration_minutes=10, date=date(2026, 3, 2))
            shop = self._shop()
            self.assertEqual(self._charm(shop, "polaris")["stars"], 1)
            self.assertIn("polaris", shop["starlight"]["lit_logs"][str(log.pk)])

    def test_the_log_list_marks_which_charm_each_log_lit(self):
        # Marked whether or not the charm is unlocked or worn.
        BitPurchase.objects.filter(user=self.user, item_id__startswith=charms.UNLOCK_PREFIX).delete()
        with self._at(2026, 3, 2, 12):
            first = self._log(20)
            second = self._log(20)
            lit = self._shop()["starlight"]["lit_logs"]
            self.assertEqual(lit[str(first["id"])], ["astra"])
            self.assertEqual(lit[str(second["id"])], ["nebula"])  # 40 minutes: past NEBULA's 30
            # Told on the commit too, but only a charm worn before is announced.
            self.assertEqual([(s["charm"], s["held"]) for s in second["star_lit"]], [("nebula", False)])
            self.assertEqual(self._post("charm", {"unlock": "nebula"}).status_code, 200)
            self.assertEqual(self._post("charm", {"wear": "nebula"}).status_code, 200)
        with self._at(2026, 3, 3, 12):
            self._log(20)
            lit = [(s["charm"], s["held"]) for s in self._log(20)["star_lit"]]
            self.assertEqual(lit, [("nebula", True)])

    def test_nova_has_no_guard_and_aurora_no_shield(self):
        self._wearing("nova", 6, 180)
        with self._at(2026, 3, 2, 12):
            light = self._shop()["starlight"]
            self.assertEqual((light["stars"], light["has_guard"], light["guard_on"], light["shield_on"]), (12, False, False, True))
            self._post("charm", {"wear": "aurora"})
        with self._at(2026, 3, 3, 13):
            light = self._shop()["starlight"]
            self.assertEqual((light["has_guard"], light["shield_cost"], light["shield_on"]), (True, None, False))

    def test_orion_hunts_harder_once_settled_in(self):
        self._no_duty()
        self._wearing("orion", 6, 100)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            self.assertEqual(self._log(30)["challenge_hit"]["damage"], 36)  # x1.2
            self.assertEqual(self._wish("aim").status_code, 200)
            self.assertEqual(self._wish("aim").status_code, 400)  # one waiting
            hit = self._log(30)["challenge_hit"]
            self.assertEqual((hit["damage"], hit["wishes"]), (54, ["aim"]))
            self.assertEqual(self._wish("volley").status_code, 200)
            self.assertEqual([self._log(30)["challenge_hit"]["damage"] for _ in range(4)], [47, 47, 47, 36])
            self.assertEqual(self._shop()["starlight"]["stars"], 2)  # 7 (1/1's long log too) - 2 - 3
            self.assertEqual(self._wish("quarry").status_code, 400)  # 5 stars
        # Taken off: no hunt, and it rests a week before it can go back on.
        with self._at(2026, 3, 2, 13):
            self._post("charm", {"wear": "astra"})
            self.assertEqual(self._log(30)["challenge_hit"]["damage"], 30)
            self.assertEqual(self._post("charm", {"wear": "orion"}).status_code, 400)

    def test_quarry_halves_the_counters(self):
        self._no_duty()
        self._wearing("orion", 6, 100)
        with self._at(2026, 3, 2, 12):
            self._buy("raid_titan")
            self.assertEqual(self._wish("quarry").status_code, 200)
            self.assertEqual(self._wish("quarry").status_code, 400)
            hit = self._log(30)["challenge_hit"]
            self.assertEqual((hit["damage"], hit["counter"]), (45, 21))  # 30 x1.2 x1.25; 42 halved
        with self._at(2026, 3, 3, 13):
            self.assertEqual(self._log(30)["challenge_hit"]["counter"], 42)

    def _aurora(self, days):
        with self._at(2026, 2, 9, 12):
            self._post("charm", {"wear": "aurora"})
        for day in range(days):
            with self._at(2026, 2, 10 + day, 12):
                StudyLog.objects.create(
                    user=self.user, duration_minutes=60, date=date(2026, 2, 10 + day), bonus_item="overclock", bonus_bits=100
                )

    def test_ember_stretches_the_running_buff_once(self):
        self._no_duty()
        self._aurora(8)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._shop()["starlight"]["stars"], 8)
            self.assertEqual(self._wish("ember").status_code, 400)  # nothing running
            self._buy("overclock")
            before = BitPurchase.objects.get(user=self.user, item_id="overclock").expires_at
            self.assertEqual(self._wish("ember").status_code, 200)
            after = BitPurchase.objects.get(user=self.user, item_id="overclock").expires_at
            self.assertEqual(after - before, timedelta(hours=12))
            self.assertEqual(self._wish("ember").status_code, 400)  # once a buff

    def test_afterglow_cuts_the_cooldowns_running(self):
        self._no_duty()
        self._aurora(8)
        with self._at(2026, 3, 2, 12):
            self.assertEqual(self._wish("afterglow").status_code, 400)  # nothing cooling
            BitPurchase.objects.create(
                user=self.user, item_id="overclock", price=600, expires_at=datetime(2026, 3, 2, 11, tzinfo=self.tokyo),
                state={"ended_at": datetime(2026, 3, 2, 11, tzinfo=self.tokyo).isoformat()},
            )
            self.assertIn("overclock", self._shop()["buff_cooldowns"])  # 12 hours: until 23:00
            self.assertEqual(self._wish("afterglow").status_code, 200)
            self.assertNotIn("overclock", self._shop()["buff_cooldowns"])

    # ---- bank
    def test_loans_have_limits_one_at_a_time_and_interest(self):
        with self._at(2026, 3, 2, 12):
            res = self._post("bank", {"action": "borrow", "plan": "study", "amount": 100})
            self.assertEqual(res.status_code, 400)  # nothing studied in 30 days
            self._log(600)
            before = self._shop()["bits"]["balance"]
            self.assertEqual(self._post("bank", {"action": "borrow", "plan": "study", "amount": 300}).status_code, 200)
            self.assertEqual(self._post("bank", {"action": "borrow", "plan": "study", "amount": 1}).status_code, 400)
            self.assertEqual(self._post("bank", {"action": "borrow", "plan": "standard", "amount": 10000}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before + 10300)
        with self._at(2026, 3, 4, 12):
            loans = {l["plan"]: l for l in self._shop()["bank"]["loans"]}
            self.assertEqual(loans["standard"]["owed"], 10100)  # 0.5% a day
            self.assertEqual(loans["study"]["owed"], 300)  # interest-free for 14 days
            res = self._post("bank", {"action": "repay", "loan": loans["standard"]["id"], "amount": 99999})
            self.assertEqual(res.status_code, 200)
            self.assertNotIn("standard", {l["plan"] for l in res.data["bank"]["loans"]})
        with self._at(2026, 3, 17, 12):
            loans = {l["plan"]: l for l in self._shop()["bank"]["loans"]}
            self.assertEqual(loans["study"]["owed"], 303)
        for bad in ({"action": "borrow", "plan": "emergency", "amount": 5}, {"action": "deposit", "amount": -5},
                    {"action": "deposit", "amount": True}, {"action": "nope"}):
            self.assertEqual(self._post("bank", bad).status_code, 400, bad)

    def test_the_vault_pays_on_study_days_only(self):
        with self._at(2026, 3, 2, 10):
            before = self._shop()["bits"]["balance"]
            self.assertEqual(self._post("bank", {"action": "deposit", "amount": 10000}).status_code, 200)
            self.assertEqual(self._shop()["bits"]["balance"], before - 10000)
            self._log(60)
        with self._at(2026, 3, 4, 10):
            vault = self._shop()["bank"]["vault"]
            self.assertEqual((vault["balance"], vault["interest"]), (10050, 50))  # 3/3 had no study
            self.assertEqual(self._post("bank", {"action": "withdraw", "amount": 10051}).status_code, 400)
            self.assertEqual(self._post("bank", {"action": "withdraw", "amount": 10050}).status_code, 200)

    def test_the_summary_keeps_the_vault_out_of_the_wallet(self):
        # The client rebuilds the wallet from the logs plus the server's flows:
        # without `bank` a deposit would stay in the header balance.
        with self._at(2026, 3, 2, 10):
            self._log(30)
            self._post("bank", {"action": "borrow", "plan": "standard", "amount": 1000})
            self._post("bank", {"action": "deposit", "amount": 4000})
            shop = self._shop()
            bits = shop["bits"]
            self.assertEqual(bits["bank"], 1000 - 4000)
            self.assertEqual(
                bits["balance"],
                bits["earned"] - bits["spent"] + bits["trade"] + bits["bank"],
            )
            self.assertEqual(shop["bank"]["vault"]["balance"], 4000)
            self.assertEqual(shop["bank"]["vault"]["today_minutes"], 30)
            history = shop["bank"]["history"]
            self.assertEqual([(h["kind"], h["amount"]) for h in history], [("deposit", 4000), ("loan", 1000)])
            self.assertEqual(history[1]["plan"], "standard")
            self._post("bank", {"action": "repay", "loan": history[1]["id"], "amount": 100})
            self.assertEqual(self._shop()["bank"]["history"][0]["plan"], "standard")

    def test_a_reset_forgets_the_bank_and_the_charms(self):
        with self._at(2026, 3, 2, 12):
            self._post("charm", {"wear": "nova"})
            self._post("bank", {"action": "borrow", "plan": "standard", "amount": 1000})
            self._post("bank", {"action": "deposit", "amount": 500})
            self.assertEqual(self.client.post("/api/bits/reset/", {}, format="json").status_code, 200)
            shop = self._shop()
            self.assertEqual((shop["starlight"]["charm"], shop["starlight"]["worn"]), ("astra", False))
            self.assertIsNone(shop["starlight"]["charms"]["worn"])
            self.assertEqual((shop["bank"]["owed"], shop["bank"]["vault"]["balance"]), (0, 0))

    def test_a_backup_brings_the_bank_and_the_charm_back(self):
        from .backup import export_economy

        with self._at(2026, 3, 2, 12):
            self._post("charm", {"wear": "nova"})
            self._post("bank", {"action": "borrow", "plan": "standard", "amount": 1000})
            saved = export_economy(self.user)
            saved["bank"][0]["plan"] = "standard"
            BitPurchase.objects.filter(user=self.user).delete()
            from .models import BankEntry

            BankEntry.objects.filter(user=self.user).delete()
            UserProfile.objects.filter(user=self.user).update(charm="", charm_log=[], shields=[])
            restore_economy(self.user, saved, {})
            shop = self._shop()
            self.assertEqual(shop["starlight"]["charm"], "nova")
            self.assertEqual(shop["bank"]["loans"][0]["owed"], 1000)
