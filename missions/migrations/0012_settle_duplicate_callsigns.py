"""Settle callsigns that clash within a mission, now that a mission's callsigns are unique.

Stored callsigns with repeated spaces are tidied first (`normalize_callsign` now collapses
them). Then, in each live mission, the owner and then the earliest-joined active member keep a
callsign; each later one is numbered (`HAWK 2`, note `numbered`) and the change is logged as
`member`/`callsign_changed` with that member as actor, like any other change of shown callsign.
Departing members don't count, as in `missions.identity.taken_callsigns`.
"""

import re
import time

from django.db import migrations

CALLSIGN_MAX = 16
NUMBERED = "numbered"
_SPACES = re.compile(r" {2,}")


def _numbered(base, taken):
    # A copy of missions.identity.numbered, so this migration doesn't change with the app code.
    n = 2
    while True:
        suffix = f" {n}"
        candidate = f"{base[: CALLSIGN_MAX - len(suffix)].rstrip()}{suffix}"
        if candidate not in taken:
            return candidate
        n += 1


def _tidy(model, column):
    for pk, value in model.objects.filter(**{f"{column}__contains": "  "}).values_list(
        "pk", column
    ):
        model.objects.filter(pk=pk).update(**{column: _SPACES.sub(" ", value).strip()})


def settle_duplicates(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Mission = apps.get_model("missions", "Mission")
    MissionMember = apps.get_model("missions", "MissionMember")
    MissionEvent = apps.get_model("missions", "MissionEvent")

    _tidy(User, "preferred_callsign")
    _tidy(MissionMember, "callsign")
    _tidy(MissionMember, "mission_callsign")

    mission_ids = Mission.objects.filter(deleted_at__isnull=True).values_list("pk", flat=True)
    for mission_id in mission_ids.iterator(chunk_size=500):
        members = MissionMember.objects.filter(mission_id=mission_id, state="active").order_by(
            "-is_owner", "joined_at", "pk"
        )
        rows = list(members.values_list("pk", "public_id", "callsign"))
        # Every callsign shown counts as taken for numbering; `seen` decides who holds it first.
        taken = {callsign for _, _, callsign in rows if callsign}
        seen = set()
        for pk, public_id, callsign in rows:
            if not callsign:
                continue
            if callsign not in seen:
                seen.add(callsign)
                continue
            new = _numbered(callsign, taken)
            taken.add(new)
            MissionMember.objects.filter(pk=pk).update(
                mission_callsign=new, callsign_note=NUMBERED, callsign=new
            )
            MissionEvent.objects.create(
                mission_id=mission_id,
                actor_public_id=public_id,
                actor_callsign=new,
                occurred_at=int(time.time() * 1000),
                subject="member",
                subject_id=public_id,
                action="callsign_changed",
                fields=["callsign"],
                values={"callsign": new, "note": NUMBERED},
                target_public_id=public_id,
                subject_name=callsign,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_user_names_and_rank_db_default"),
        ("missions", "0011_member_mission_identity"),
    ]

    operations = [
        migrations.RunPython(settle_duplicates, migrations.RunPython.noop),
    ]
