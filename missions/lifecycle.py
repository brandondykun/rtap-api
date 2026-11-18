"""Membership changes that end someone's access to a mission without losing their data.

A removed member, or a member of a mission its owner deletes, becomes `departing`: the mission
keeps syncing to them (read-only) until their device has copied it and acknowledges.
"""

from django.db import transaction
from django.utils import timezone

from .models import Mission, MissionMember


def _lock(mission_id) -> Mission | None:
    return Mission.objects.select_for_update().filter(pk=mission_id).first()


def end_mission(mission: Mission) -> None:
    """Delete a mission for its owner.

    With no member rows besides the owner's (active or departing) it is hard deleted. Otherwise
    it is soft deleted so the other devices can finish copying it: pending invites go, active
    members become departing, departing members keep their reason, and the owner's row goes.
    """
    with transaction.atomic():
        locked = _lock(mission.pk)
        if locked is None:
            return
        others = locked.members.exclude(user_id=locked.owner_id)
        if not others.exists():
            locked.delete()
            return
        locked.deleted_at = timezone.now()
        locked.save(update_fields=["deleted_at"])
        locked.invites.all().delete()
        others.filter(state=MissionMember.State.ACTIVE).update(
            state=MissionMember.State.DEPARTING,
            departure_reason=MissionMember.Reason.MISSION_DELETED,
            departed_at=timezone.now(),
        )
        locked.members.filter(user_id=locked.owner_id).delete()


def remove_member(mission: Mission, member: MissionMember, *, force: bool) -> None:
    """Force deletes the row; otherwise the member departs and keeps a read-only copy coming."""
    with transaction.atomic():
        if _lock(mission.pk) is None:
            return
        if force:
            member.delete()
            return
        member.state = MissionMember.State.DEPARTING
        member.departure_reason = MissionMember.Reason.REMOVED
        member.departed_at = timezone.now()
        member.save(update_fields=["state", "departure_reason", "departed_at"])


def acknowledge_departure(user, mission_id) -> None:
    """The user's device has copied the mission. Idempotent; a row that is active again (the
    user was re-invited and rejoined) is left alone."""
    with transaction.atomic():
        mission = _lock(mission_id)
        if mission is None:
            return
        MissionMember.objects.filter(
            mission=mission, user=user, state=MissionMember.State.DEPARTING
        ).delete()
        if mission.deleted_at is not None and not mission.members.exists():
            mission.delete()
