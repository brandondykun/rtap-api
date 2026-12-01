"""Making someone an active member of a mission (accepting an invite, approving a request)."""

from . import events, identity, sharing
from .models import Mission, MissionDeparture, MissionMember


def join_mission(mission: Mission, user, *, actor) -> bool:
    """Make `user` an active member (new row, or a departing one reactivated), clear their
    ended-membership record and any other pending invite or join request of theirs for this
    mission (logged as cancelled by `actor`), settle their callsign against the other members'
    (`identity.settle_join`), and log `joined`. Call with the mission locked,
    inside a transaction, after deleting the invite or request being answered. Returns whether
    they were not an active member before."""
    membership, joined = MissionMember.objects.get_or_create(mission=mission, user=user)
    if not joined and membership.state != MissionMember.State.ACTIVE:
        membership.state = MissionMember.State.ACTIVE
        membership.departure_reason = ""
        membership.departed_at = None
        membership.departure_token = None
        membership.save(
            update_fields=["state", "departure_reason", "departed_at", "departure_token"]
        )
        joined = True
    MissionDeparture.objects.filter(mission=mission, user=user).delete()
    for invite in mission.invites.filter(invited_user=user).select_related("invited_user"):
        events.record_invite(mission, actor, invite, events.CANCELLED)
        invite.delete()
    for join_request in mission.join_requests.filter(user=user).select_related("user"):
        events.record_join_request(mission, actor, join_request, events.CANCELLED)
        join_request.delete()
    if joined:
        identity.settle_join(membership)
        events.record_member(mission, user, user, events.JOINED)
        sharing.players_changed(mission.pk)
    return joined
