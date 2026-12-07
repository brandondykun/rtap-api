from django.db import migrations


def short_codes(apps, schema_editor):
    """Every mission gets a short join code (K7MQ-4XRT) in place of its long one; pending
    requests are untouched."""
    from missions.models import new_join_code

    Mission = apps.get_model("missions", "Mission")
    taken = set()
    for mission in Mission.objects.only("pk").iterator():
        code = new_join_code()
        while code in taken:
            code = new_join_code()
        taken.add(code)
        Mission.objects.filter(pk=mission.pk).update(join_code=code)


class Migration(migrations.Migration):
    dependencies = [("missions", "0018_backfill_mission_seats")]

    operations = [migrations.RunPython(short_codes, migrations.RunPython.noop)]
