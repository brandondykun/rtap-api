"""Who may share what: every sharing check in one place.

Sharing is paid and only the host pays. A mission is shared while it is running
(`sharing_state`): started by its host, not ended, used in the last `idle_end_hours`, and
covered by the host's subscription or the Op Pass bound to it. That is worked out each time it
is read, so a lapse or an idle mission needs no job. Members need no subscription.

Each enforcement point (joining, uploads, live locations) asks this module, so the rules change
here and nowhere else.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from core.exceptions import ApiError
from core.site_settings import get_site_settings
from missions.models import Mission, MissionMember

from .access import active_subscription
from .models import Subscription

# A mission's sharing state (sharing_state), in the order they are checked.
NOT_STARTED = "not_started"
ENDED = "ended"
IDLE = "idle"
LAPSED = "lapsed"
RUNNING = "running"
SHARING_STATES = (NOT_STARTED, ENDED, IDLE, LAPSED, RUNNING)

MISSION_NOT_RUNNING = "mission_not_running"
MISSION_NOT_RUNNING_DETAIL = "This mission isn't running. Its host needs to start it first."


@dataclass(frozen=True)
class Decision:
    """Allowed, or refused with an API error code and a message for the user."""

    allowed: bool
    code: str = ""
    detail: str = ""

    def raise_if_refused(self, status: int = 403) -> None:
        if not self.allowed:
            raise ApiError(self.code, self.detail, status)


ALLOWED = Decision(True)
NOT_RUNNING = Decision(False, MISSION_NOT_RUNNING, MISSION_NOT_RUNNING_DETAIL)


def can_share_live(user, mission: Mission) -> Decision:
    """Sharing and seeing live positions in a mission the user is an active member of."""
    return ALLOWED if is_running(mission) else NOT_RUNNING


def require_can_join(mission: Mission) -> None:
    """Someone joining (accepting an invite, or approved): the mission is running (409
    mission_not_running) and has a free seat (409 mission_full). A host who downgraded below
    the players they have keeps them all, but no one new can join."""
    at = timezone.now()
    if not is_running(mission, at):
        raise ApiError(MISSION_NOT_RUNNING, MISSION_NOT_RUNNING_DETAIL, 409)
    seats, count = mission_seats(mission, at), players(mission)
    if count >= seats:
        raise ApiError(
            "mission_full",
            f"This mission is full: {count} of {seats} players. Its host can remove players or"
            " upgrade.",
            409,
            data={"players": count, "seats": seats},
        )


def edit_counts(mission: Mission, at: datetime, *, owner: bool) -> bool:
    """Whether an uploaded edit made at `at` (the device's time) applies; False means it is set
    aside. The owner's edits always count. A member's count while the mission runs, and when
    they were made during its latest run (offline edits that arrive after it stopped)."""
    if owner:
        return True
    now = timezone.now()
    if is_running(mission, now):
        return True
    stopped = run_stopped_at(mission, now)
    return stopped is not None and mission.started_at <= at <= stopped


def tier_seats(plan: str) -> int:
    """How many players (the host included) a mission on this tier may have."""
    return getattr(get_site_settings(), f"{plan}_seats")


def idle_after() -> timedelta:
    """How long a running mission may go without an upload or live connection."""
    return timedelta(hours=get_site_settings().idle_end_hours)


def op_pass_length() -> timedelta:
    return timedelta(hours=get_site_settings().op_pass_hours)


def players(mission: Mission) -> int:
    """Active members, the host included."""
    return mission.members.filter(state=MissionMember.State.ACTIVE).count()


def covering_pass(mission: Mission, at: datetime | None = None) -> Subscription | None:
    """The Op Pass bound to this mission that is still running at `at`, or None."""
    at = at or timezone.now()
    return (
        mission.op_passes.filter(kind=Subscription.Kind.OP_PASS, expires_at__gt=at)
        .order_by("-expires_at")
        .first()
    )


def unused_passes(user):
    """The user's Op Passes not yet bound to a mission."""
    return Subscription.objects.filter(
        user=user, kind=Subscription.Kind.OP_PASS, mission__isnull=True, expires_at__isnull=True
    )


def mission_seats(mission: Mission, at: datetime | None = None) -> int | None:
    """How many players the host's entitlement allows in this mission at `at`: the larger of
    their subscription's tier and the bound Op Pass's. None when neither covers it."""
    at = at or timezone.now()
    seats = []
    if mission.owner_id is not None:
        subscription = active_subscription(mission.owner, at=at)
        if subscription is not None:
            seats.append(tier_seats(subscription.plan))
    op_pass = covering_pass(mission, at)
    if op_pass is not None:
        seats.append(tier_seats(op_pass.plan))
    return max(seats, default=None)


def sharing_state(mission: Mission, at: datetime | None = None) -> str:
    """Whether the mission is running, or why not."""
    at = at or timezone.now()
    if mission.started_at is None:
        return NOT_STARTED
    if mission.ended_at is not None:
        return ENDED
    if mission.last_activity_at is None or mission.last_activity_at <= at - idle_after():
        return IDLE
    if mission_seats(mission, at) is None:
        return LAPSED
    return RUNNING


def is_running(mission: Mission, at: datetime | None = None) -> bool:
    return sharing_state(mission, at) == RUNNING


def _covered_until(mission: Mission, at: datetime) -> datetime | None:
    """When the host's cover for this mission last ran out before `at`."""
    ends = []
    if mission.owner_id is not None:
        ends += Subscription.objects.filter(
            user_id=mission.owner_id,
            kind=Subscription.Kind.SUBSCRIPTION,
            expires_at__lte=at,
        ).values_list("expires_at", flat=True)
    ends += mission.op_passes.filter(expires_at__lte=at).values_list("expires_at", flat=True)
    return max(ends, default=None)


def run_stopped_at(mission: Mission, at: datetime | None = None) -> datetime | None:
    """When the mission's latest run stopped; None while running or if it never ran."""
    at = at or timezone.now()
    state = sharing_state(mission, at)
    if state == ENDED:
        return mission.ended_at
    if state == IDLE and mission.last_activity_at is not None:
        return mission.last_activity_at + idle_after()
    if state == LAPSED:
        return _covered_until(mission, at)
    return None
