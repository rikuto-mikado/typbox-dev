"""
Retires the MY ROOM pieces the catalog quality pass took out (see
furniture_catalog.json's history): exact duplicates, clutter that doesn't
belong in a room, low-effort sprites and garish colourways. Their purchases
are deleted, which hands the BITS back (the ledger counts what purchases
cost), and a piece held in reserve is let go. Rooms drop the pieces on their
own when they are next read (furniture.sanitize_layout: a retired wall or
floor falls back to the starter one), and a backup that still lists them
imports without them (backup.py skips ids the catalog no longer has).
"""

from django.db import migrations

REMOVED = [
    # Exact or near duplicates: the OPERATIONS MAP frames that rendered identically to the
    # base, and the TRASH SORTER (a second set of RECYCLE BINS).
    "intel_map_wall__walnut",
    "intel_map_wall__ebony",
    "intel_map_wall__cherry",
    "intel_map_wall__oak",
    "trash_sorter",
    "trash_sorter__white",
    "trash_sorter__black",
    "trash_sorter__chrome",
    # Clutter that doesn't belong in a study or living room.
    "night_clutter",
    "clothes_pile",
    "water_case",
    "rice_bag",
    "pickle_crock",
    "cardboard_boxes",
    "cyber_cable_mess",
    "cyber_cable_mess__pink",
    "cyber_cable_mess__teal",
    "cyber_cable_mess__purple",
    "cyber_cable_mess__orange",
    # Low-effort or unreadable sprites (whole families).
    "light_switch",
    "intercom",
    "ups_battery",
    "stick_vacuum",
    "stick_vacuum__lemon",
    "stick_vacuum__red",
    "stick_vacuum__sage",
    "e_scooter",
    "e_scooter__black",
    "e_scooter__white",
    "e_scooter__red",
    "projector_mount",
    "projector_mount__white",
    "projector_mount__black",
    "vr_stand",
    "vr_stand__white",
    "vr_stand__black",
    "range_hood",
    "range_hood__chrome",
    "range_hood__black",
    "range_hood__white",
    # Neon colourways that flattened the sprite's shading.
    "beanbag__lime",
    "drawer_tower__lemon",
    "hw_parts_drawers__lemon",
    "dc_fire_extinguisher__lemon",
    "cyber_crates__lemon",
    "cyber_crates__green",
    # Garish or noisy walls and floors (the tasteful colourways of each pattern stay).
    "wall_subway__mint",
    "wall_hex__teal",
    "wall_stars__purple",
    "wall_sunset__purple",
    "wall_sunset__teal",
    "wall_plaid__forest",
    "wall_circuit__purple",
    "wall_grid__sky",
    "wall_grid__mint",
    "wall_gingham__red",
    "wall_gingham__blue",
    "wall_scallop__mint",
    "wall_scallop__mustard",
    "wall_clouds__sky",
    "wall_check__green",
    "wall_zellige__green",
    "wall_chevron__mustard",
    "floor_tile__blue",
    "floor_checker_big__red",
    "floor_checker_big__mint",
    "floor_checker_big__mustard",
    "hw_rubber_floor__green",
    "hw_rubber_floor__orange",
    "intel_persian_floor__purple",
    "floor_vinyl__blue",
    "floor_hex_tile__green",
    "floor_carpet_tile__green",
    "floor_epoxy__teal",
    "floor_shag__green",
]


def forwards(apps, schema_editor):
    BitPurchase = apps.get_model("tracker", "BitPurchase")
    UserProfile = apps.get_model("tracker", "UserProfile")
    BitPurchase.objects.filter(item_id__in=REMOVED).delete()
    UserProfile.objects.filter(shop_reserve__in=REMOVED).update(shop_reserve="")


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0042_refund_legacy_charms_blessings"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
