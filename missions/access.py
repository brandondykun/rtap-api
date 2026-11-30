from accounts.models import User
from core.exceptions import ApiError

from .models import Mission, MissionJoinRequest, MissionMember


def _not_found() -> ApiError:
    return ApiError("not_found", "Not found.", 404)


def visible_mission_or_404(user: User, mission_id) -> Mission:
    """The mission if the user is an active member of it and it isn't deleted; otherwise the
    same 404 as a mission that doesn't exist."""
    try:
        return Mission.objects.get(
            pk=mission_id,
            deleted_at__isnull=True,
            members__user=user,
            members__state=MissionMember.State.ACTIVE,
        )
    except (Mission.DoesNotExist, ValueError, TypeError):
        raise _not_found() from None


def lock_live_mission_or_404(mission_id) -> Mission:
    """Lock the mission row (inside a transaction); a deleted or missing mission is a 404."""
    mission = (
        Mission.objects.select_for_update().filter(pk=mission_id, deleted_at__isnull=True).first()
    )
    if mission is None:
        raise _not_found()
    return mission


def lock_owned_mission_or_error(user: User, mission_id) -> Mission:
    """Lock the mission for an owner-only change (inside a transaction): 404 when the user
    can't see it, 403 `not_mission_owner` when they can but don't own it."""
    visible_mission_or_404(user, mission_id)
    mission = lock_live_mission_or_404(mission_id)
    if not is_owner(user, mission):
        raise ApiError("not_mission_owner", "Only the mission owner can do that.", 403)
    return mission


def active_membership(user: User, mission: Mission) -> MissionMember | None:
    return MissionMember.objects.filter(
        mission=mission, user=user, state=MissionMember.State.ACTIVE
    ).first()


def is_owner(user: User, mission: Mission) -> bool:
    return mission.owner_id is not None and mission.owner_id == user.pk


def seats_used(mission: Mission) -> int:
    """Active members plus pending invites and pending join requests (departing members and
    declined requests don't count)."""
    return (
        mission.members.filter(state=MissionMember.State.ACTIVE).count()
        + mission.invites.count()
        + mission.join_requests.filter(state=MissionJoinRequest.State.PENDING).count()
    )


def can_invite(user: User, mission: Mission) -> bool:
    """The owner, or any active member when the mission lets members invite."""
    if is_owner(user, mission):
        return True
    return mission.members_can_invite and active_membership(user, mission) is not None
