"""Who may join a mission's live socket: the same checks as BearerAuthentication, then
membership and that the mission is running. Sync (ORM); the consumer calls these through
``database_sync_to_async``."""

from dataclasses import dataclass
from datetime import UTC, datetime

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import Session, User
from accounts.sessions import user_can_use_sessions
from accounts.terms import needs_terms
from accounts.tokens import decode
from core.exceptions import ApiError
from missions.access import active_membership
from missions.models import Mission
from missions.sharing import note_activity
from subscriptions.entitlements import can_share_live

from . import hooks
from .protocol import (
    MISSION_NOT_RUNNING,
    NOT_A_MEMBER,
    SESSION_REVOKED,
    TERMS_NEEDED,
    TOKEN_INVALID,
)


@dataclass(frozen=True)
class Granted:
    user: User
    session_id: str
    public_id: str
    # The mission's `location_stopped_at` when last checked (connect, then every re-check).
    stopped_at: datetime | None = None


@dataclass(frozen=True)
class Allowed:
    """Still allowed; what the consumer keeps from the mission."""

    stopped_at: datetime | None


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
    result = _may_share(session.user, mission_id)
    if isinstance(result, Refused):
        return result
    return Granted(session.user, str(session.id), session.user.public_id, result.stopped_at)


def recheck(session_id, user_id, mission_id) -> Allowed | Refused:
    """Re-run the checks for an open connection; the session may have ended since it joined."""
    try:
        session = Session.objects.select_related("user").get(pk=session_id, user_id=user_id)
    except (Session.DoesNotExist, ValueError, ValidationError):
        return Refused(SESSION_REVOKED)
    if not session.is_live or not user_can_use_sessions(session.user):
        return Refused(SESSION_REVOKED)
    return _may_share(session.user, mission_id)


def _may_share(user, mission_id) -> Allowed | Refused:
    """A missing or deleted mission counts as one the user isn't a member of."""
    if needs_terms(user):
        return Refused(TERMS_NEEDED)
    try:
        mission = Mission.objects.filter(pk=mission_id, deleted_at__isnull=True).first()
    except (ValueError, ValidationError):
        mission = None
    if mission is None or active_membership(user, mission) is None:
        return Refused(NOT_A_MEMBER)
    if not can_share_live(user, mission).allowed:
        hooks.wipe_stopped_mission(mission.pk)
        return Refused(MISSION_NOT_RUNNING)
    # An open live connection keeps a running mission from going idle (checked every 60 s).
    note_activity([mission.pk])
    return Allowed(mission.location_stopped_at)


def acknowledges(stopped_at: datetime | None, ack_stop: str | None) -> bool:
    """Whether `ack_stop` (ISO 8601 from the app) is at or after the owner's stop `stopped_at`.
    No stop: always. An unparseable `ack_stop` acknowledges nothing; one without a zone is UTC."""
    if stopped_at is None:
        return True
    if ack_stop is None:
        return False
    try:
        acked = parse_datetime(ack_stop)
    except ValueError:
        return False
    if acked is None:
        return False
    if timezone.is_naive(acked):
        acked = acked.replace(tzinfo=UTC)
    return acked >= stopped_at


def current_stop(mission_id) -> datetime | None:
    """The mission's `location_stopped_at` as committed now (one primary-key query).

    Read again after storing a position: the owner's stop may have committed (and its wipe run)
    between the check and the store write, which would leave this position shown."""
    return (
        Mission.objects.filter(pk=mission_id).values_list("location_stopped_at", flat=True).first()
    )


def stop_acknowledged(mission: Mission, ack_stop: str | None) -> bool:
    """Whether a position with this `ack_stop` may be stored in the mission."""
    return acknowledges(mission.location_stopped_at, ack_stop)
