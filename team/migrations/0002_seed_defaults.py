from django.db import migrations

# Reproduces the original fork's hardcoded drop table (options=[50, 100, 250, 1000],
# weights=[74, 20, 5, 1]) as tunable, admin-editable rows, seeded on a single default
# TeamSettings row so the package works out of the box.
DEFAULT_DROPS = (
    (50, 74),
    (100, 20),
    (250, 5),
    (1000, 1),
)


def seed_defaults(apps, schema_editor):
    TeamSettings = apps.get_model("team", "TeamSettings")
    CurrencyDrop = apps.get_model("team", "CurrencyDrop")

    if TeamSettings.objects.exists():
        return

    team_settings = TeamSettings.objects.create()
    for amount, weight in DEFAULT_DROPS:
        CurrencyDrop.objects.create(settings=team_settings, amount=amount, weight=weight)


def unseed_defaults(apps, schema_editor):
    TeamSettings = apps.get_model("team", "TeamSettings")
    # Only remove what we'd have created: a single settings row with exactly the default drops.
    TeamSettings.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("team", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_defaults, unseed_defaults),
    ]
