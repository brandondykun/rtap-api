import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

import missions.models


def backfill(apps, schema_editor):
    Mission = apps.get_model("missions", "Mission")
    Member = apps.get_model("missions", "MissionMember")
    for mission in Mission.objects.select_related("owner").iterator():
        mission.join_code = missions.models.new_join_code()
        if mission.owner is not None:
            mission.owner_public_id = mission.owner.public_id
        mission.save(update_fields=["join_code", "owner_public_id"])
    for member in Member.objects.select_related("user", "mission").iterator():
        member.public_id = member.user.public_id
        member.callsign = member.user.preferred_callsign
        member.is_owner = member.mission.owner_id == member.user_id
        member.save(update_fields=["public_id", "callsign", "is_owner"])


class Migration(migrations.Migration):
    dependencies = [
        ("missions", "0007_powersync_publication_events"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="mission",
            name="members_can_invite",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="mission",
            name="owner_public_id",
            field=models.CharField(blank=True, default="", max_length=9),
            preserve_default=False,
        ),
        # Added without the unique constraint so existing rows can each get their own code.
        migrations.AddField(
            model_name="mission",
            name="join_code",
            field=models.CharField(default="", max_length=32),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="missionmember",
            name="public_id",
            field=models.CharField(blank=True, default="", max_length=9),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="missionmember",
            name="callsign",
            field=models.CharField(blank=True, default="", max_length=16),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="missionmember",
            name="is_owner",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="mission",
            name="join_code",
            field=models.CharField(
                default=missions.models.new_join_code, max_length=32, unique=True
            ),
        ),
        migrations.CreateModel(
            name="MissionJoinRequest",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "state",
                    models.CharField(
                        choices=[("pending", "Pending"), ("declined", "Declined")],
                        default="pending",
                        max_length=16,
                    ),
                ),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                (
                    "answered_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "mission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="join_requests",
                        to="missions.mission",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mission_join_requests",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "mission_join_requests",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("mission", "user"), name="unique_mission_join_request"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="MissionDeparture",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                (
                    "reason",
                    models.CharField(
                        choices=[
                            ("removed", "Removed"),
                            ("mission_deleted", "Mission Deleted"),
                            ("left", "Left"),
                            ("force_removed", "Force Removed"),
                        ],
                        max_length=16,
                    ),
                ),
                ("at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "mission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="departures",
                        to="missions.mission",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mission_departures",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "mission_departures",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("mission", "user"), name="unique_mission_departure"
                    )
                ],
            },
        ),
    ]
