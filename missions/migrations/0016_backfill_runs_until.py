from django.db import migrations


def backfill(apps, schema_editor):
    """Started missions from before runs_until existed: when they run until, as Start now writes it."""
    from subscriptions import entitlements

    Mission = apps.get_model("missions", "Mission")
    real = entitlements.Mission
    for row in Mission.objects.filter(started_at__isnull=False, runs_until__isnull=True):
        mission = real.objects.get(pk=row.pk)
        runs_until = entitlements.compute_runs_until(mission)
        if runs_until is not None:
            Mission.objects.filter(pk=row.pk).update(runs_until=runs_until)


class Migration(migrations.Migration):
    dependencies = [("missions", "0015_mission_runs_until"), ("subscriptions", "0004_op_pass_mission")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
