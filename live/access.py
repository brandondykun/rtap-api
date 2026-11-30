"""Who may join a mission's live socket: the same checks as BearerAuthentication, then
membership and that the mission is running. Sync (ORM); the consumer calls these through
``database_sync_to_async``."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError

from accounts.models import Session, User
from accounts.sessions import user_can_use_sessions
from accounts.tokens import decode
from core.exceptions import ApiError
from missions.access import active_membership
from missions.models import Mission
from missions.sharing import note_activity
from subscriptions.entitlements import can_share_live

from .protocol import MISSION_NOT_RUNNING, NOT_A_MEMBER, SESSION_REVOKED, TOKEN_INVALID


@dataclass(frozen=True)
class Granted:
    user: User
    session_id: str
    public_id: str


@dataclass(frozen=True)
class Refused:
    reason: str


def check(token: str, mission_id: str) -> Granted | Refused:
    """Check an access token and the user's right to share live in the mission."""
    try:
        claims = decode(token, "access")
    except ApiError:
        return Refused(TOKEN_INVALID)
    try:
        session = Session.objects.select_related("user").get(
            pk=claims["sid"], user_id=claims["sub"]
        )
    except (Session.DoesNotExist, ValueError, ValidationError):
        return Refused(TOKEN_INVALID)
    if not session.is_live or not user_can_use_sessions(session.user):
        return Refused(SESSION_REVOKED)
    refused = _may_share(session.user, mission_id)
    if refused is not None:
        return refused
    return Granted(session.user, str(session.id), session.user.public_id)


def recheck(session_id, user_id, mission_id) -> Refused | None:
    """Re-run the checks for an open connection; the session may have ended since it joined."""
    try:
        session = Session.objects.select_related("user").get(pk=session_id, user_id=user_id)
    except (Session.DoesNotExist, ValueError, ValidationError):
        return Refused(SESSION_REVOKED)
    if not session.is_live or not user_can_use_sessions(session.user):
        return Refused(SESSION_REVOKED)
    return _may_share(session.user, mission_id)


def _may_share(user, mission_id) -> Refused | None:
    """A missing or deleted mission counts as one the user isn't a member of."""
    try:
        mission = Mission.objects.filter(pk=mission_id, deleted_at__isnull=True).first()
    except (ValueError, ValidationError):
        mission = None
    if mission is None or active_membership(user, mission) is None:
        return Refused(NOT_A_MEMBER)
    if not can_share_live(user, mission).allowed:
        return Refused(MISSION_NOT_RUNNING)
    # An open live connection keeps a running mission from going idle (checked every 60 s).
    note_activity([mission.pk])
    return None
