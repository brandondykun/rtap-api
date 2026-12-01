from django.db import migrations


def backfill(apps, schema_editor):
    """Started missions from before the seat fields: their seats, as Start now writes them."""
    from subscriptions import entitlements

    Mission = apps.get_model("missions", "Mission")
    real = entitlements.Mission
    for row in Mission.objects.filter(started_at__isnull=False, deleted_at__isnull=True):
        mission = real.objects.get(pk=row.pk)
        Mission.objects.filter(pk=row.pk).update(**entitlements.synced_seats(mission))


class Migration(migrations.Migration):
    dependencies = [("missions", "0017_mission_seats"), ("subscriptions", "0006_test_store_source")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
