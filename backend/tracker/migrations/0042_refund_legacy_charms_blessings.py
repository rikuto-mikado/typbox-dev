"""Refunds the retired STARLIGHT charms and old BLESSING wears and unlocks.

Their BitPurchase rows were still counted as spent after the economy overhaul
(0041). Deleting them hands those BITS back: the balance is derived from the
purchase rows, so nothing else needs to change. Not reversible (the rows are
gone), so going back simply leaves the refund in place.
"""

from django.db import migrations

LEGACY_PREFIXES = ("charm:", "unlock:charm:", "blessing:", "unlock:blessing:")


def refund_legacy_purchases(apps, schema_editor):
    BitPurchase = apps.get_model("tracker", "BitPurchase")
    for prefix in LEGACY_PREFIXES:
        BitPurchase.objects.filter(item_id__startswith=prefix).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("tracker", "0041_economy_overhaul"),
    ]

    operations = [
        migrations.RunPython(refund_legacy_purchases, migrations.RunPython.noop),
    ]
