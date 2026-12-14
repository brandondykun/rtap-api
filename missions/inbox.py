"""Tells users (through the synced `Inbox` row) that their invites or join requests changed.

Who: the invitee or requester, and the mission's approvers, the people `access.can_invite`
allows (its owner, and every active member while members can invite), as they see its pending
invites and requests on Team. Stamped in the change's own transaction, by signal.
"""

from django.utils import timezone

from .models import Inbox, Mission, MissionMember


def approvers(mission: Mission) -> set:
    """The ids of the users who see the mission's pending invites and requests."""
    ids = {mission.owner_id} if mission.owner_id else set()
    if mission.members_can_invite:
        ids |= set(
            MissionMember.objects.filter(
                mission=mission, state=MissionMember.State.ACTIVE, user__isnull=False
            ).values_list("user_id", flat=True)
        )
    return ids


def stamp(user_ids) -> None:
    """Moves each user's inbox stamp on to now (creating the row the first time)."""
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return
    now = timezone.now()
    Inbox.objects.bulk_create(
        [Inbox(user_id=uid, changed_at=now) for uid in ids],
        update_conflicts=True,
        unique_fields=["user"],
        update_fields=["changed_at"],
    )


def stamp_for(mission_id, user_id) -> None:
    """A change to an invite or request: its invitee or requester, and the mission's approvers."""
    mission = Mission.objects.filter(pk=mission_id).first()
    stamp({user_id, *(approvers(mission) if mission else ())})
