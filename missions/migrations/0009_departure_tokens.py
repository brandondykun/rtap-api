import uuid

from django.db import migrations, models


def backfill(apps, schema_editor):
    """A token per existing departure; a departing member row shares its departure's."""
    Departure = apps.get_model("missions", "MissionDeparture")
    Member = apps.get_model("missions", "MissionMember")
    tokens = {}
    for row in Departure.objects.all():
        row.token = tokens[(row.mission_id, row.user_id)] = uuid.uuid4()
        row.save(update_fields=["token"])
    for row in Member.objects.filter(state="departing"):
        row.departure_token = tokens.get((row.mission_id, row.user_id)) or uuid.uuid4()
        row.save(update_fields=["departure_token"])


class Migration(migrations.Migration):
    dependencies = [
        ("missions", "0008_sharing"),
    ]

    operations = [
        migrations.AddField(
            model_name="missiondeparture",
            name="keep_copy",
            field=models.BooleanField(
                default=True,
                help_text="For a leave: whether the user chose to keep a copy.",
            ),
        ),
        migrations.AddField(
            model_name="missiondeparture",
            name="token",
            field=models.UUIDField(null=True),
        ),
        migrations.AddField(
            model_name="missionmember",
            name="departure_token",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="missiondeparture",
            name="token",
            field=models.UUIDField(
                default=uuid.uuid4, help_text="Names this departure (fresh each time)."
            ),
        ),
    ]
