"""Who may share what: every sharing check in one place.

Each enforcement point (joining, the sync pass, uploads, live locations, the events feed and
seat limits) asks this module, so the rules change here and nowhere else. Today every rule is
"the user has an active subscription" and the seat cap is the site-wide setting.

It also says whether a mission is running (`sharing_state`): started by its host, not ended,
used in the last `idle_end_hours`, and covered by the host's subscription or the Op Pass bound
to it. That is worked out each time it is read, so a lapse or an idle mission needs no job.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from core.exceptions import ApiError
from core.site_settings import get_site_settings
from missions.access import seats_used
from missions.models import Mission, MissionMember

from .access import active_subscription, history_cutoff
from .models import Subscription

SUBSCRIPTION_REQUIRED = "subscription_required"
SUBSCRIPTION_REQUIRED_DETAIL = "A subscription is needed to sync and share missions."

# A mission's sharing state (sharing_state), in the order they are checked.
NOT_STARTED = "not_started"
ENDED = "ended"
IDLE = "idle"
LAPSED = "lapsed"
RUNNING = "running"
SHARING_STATES = (NOT_STARTED, ENDED, IDLE, LAPSED, RUNNING)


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


def _subscribed(user, at: datetime | None = None) -> Decision:
    if active_subscription(user, at=at) is None:
        return Decision(False, SUBSCRIPTION_REQUIRED, SUBSCRIPTION_REQUIRED_DETAIL)
    return ALLOWED


def _require_subscription(user) -> Subscription:
    subscription = active_subscription(user)
    if subscription is None:
        raise ApiError(SUBSCRIPTION_REQUIRED, SUBSCRIPTION_REQUIRED_DETAIL, 403)
    return subscription


def require_can_join(user) -> None:
    """Accepting an invite or asking to join (403 subscription_required)."""
    _subscribed(user).raise_if_refused()


def sync_pass_until(user) -> datetime | None:
    """The latest a sync pass may last (None: no limit beyond the pass's own few minutes);
    raises 403 subscription_required when none is allowed."""
    return _require_subscription(user).expires_at


def require_can_upload(user) -> None:
    """Uploading a batch at all (403 subscription_required, before the body is read)."""
    _subscribed(user).raise_if_refused()


def edit_counts(user, mission: Mission, at: datetime, *, owner: bool) -> bool:
    """Whether an uploaded edit made at `at` (the device's time) applies. False means it is set
    aside. The mission's owner's edits always count."""
    if owner:
        return True
    return _subscribed(user, at=at).allowed


def can_share_live(user, mission: Mission) -> Decision:
    """Sharing and seeing live positions in a mission the user is an active member of."""
    return _subscribed(user)


def events_cutoff(user, mission: Mission) -> datetime | None:
    """Events received before this are visible in the mission's feed; None means no limit."""
    return history_cutoff(user)


def tier_seats(plan: str) -> int:
    """How many players (the host included) a mission on this tier may have."""
    return getattr(get_site_settings(), f"{plan}_seats")


def seat_cap(mission: Mission) -> int:
    """How many seats the mission has."""
    return get_site_settings().max_mission_seats


def require_free_seat(mission: Mission) -> None:
    """A new invite or join request needs a free seat (400 mission_full)."""
    if seats_used(mission) >= seat_cap(mission):
        raise ApiError("mission_full", "This mission has no free seats.", 400)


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
