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


# A store subscription renews at the end of its period, and the store's word that it did can
# reach the server a little after. While one is set to renew (`Subscription.renews`), its
# missions keep running this long past the period's end, so a renewal never stops them for a
# moment (and members' maps never turn view only and back). A reported expiry stops them at once.
RENEWAL_WAIT = timedelta(hours=1)


ALLOWED = Decision(True)
NOT_RUNNING = Decision(False, MISSION_NOT_RUNNING, MISSION_NOT_RUNNING_DETAIL)


def can_share_live(user, mission: Mission) -> Decision:
    """Sharing and seeing live positions in a mission the user is an active member of."""
    return ALLOWED if is_running(mission) else NOT_RUNNING


def require_can_join(mission: Mission) -> None:
    """Someone joining (accepting an invite, or approved): the mission is running (409
    mission_not_running) and has a free seat (409 mission_full). A mission whose host's cover
    no longer has a seat for every player (a downgrade, or a pass that made room ending) has
    stopped (see `cover_end`), so no one joins it until the host removes players and starts it."""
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
    aside. The owner's count while the mission is covered (`is_covered`, checked now: a mission
    nothing pays for is frozen). A member's count while the mission runs, and when they were made
    during its latest run (offline edits that arrive after it stopped)."""
    if owner:
        return is_covered(mission)
    now = timezone.now()
    if is_running(mission, now):
        return True
    stopped = run_stopped_at(mission, now)
    return stopped is not None and mission.started_at <= at <= stopped


def is_covered(mission: Mission, at: datetime | None = None) -> bool:
    """Whether something pays for keeping this mission on the server at `at`: its owner's
    subscription (`hosting_subscription`), or the Op Pass bound to it while that lasts. A mission
    never started is also covered by an unused Op Pass of its owner's: sharing with only a pass
    uploads the mission and its rows before `/start/` binds the pass."""
    at = at or timezone.now()
    if mission.owner_id is not None and hosting_subscription(mission.owner, at) is not None:
        return True
    if mission.started_at is not None:
        return covering_pass(mission, at) is not None
    return mission.owner_id is not None and unused_passes(mission.owner_id).exists()


def is_paid_for(mission: Mission, at: datetime | None = None) -> bool:
    """Whether something pays for keeping this mission on the server at `at`, for the daily
    sweep (`missions.cover`): its owner's subscription (`hosting_subscription`), or, started,
    the Op Pass bound to it while that lasts. Unlike `is_covered`, an unused Op Pass doesn't
    count: it would keep every never-started mission on the server for as long as it goes
    unused."""
    at = at or timezone.now()
    if mission.owner_id is not None and hosting_subscription(mission.owner, at) is not None:
        return True
    return mission.started_at is not None and covering_pass(mission, at) is not None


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


def can_share_new_mission(user, at: datetime | None = None) -> bool:
    """Whether the user may put a new mission on the server (share it, ready to start): they hold
    something to start it with, an active subscription or an unused Op Pass. The app checks the
    same before sharing; this keeps a free account from making server missions another way."""
    return active_subscription(user, at) is not None or unused_passes(user).exists()


def hosted_missions(user) -> int:
    """The missions the user hosts on the server, running or stopped (deleted ones don't count)."""
    return Mission.objects.filter(owner=user, deleted_at__isnull=True).count()


def at_mission_limit(user) -> bool:
    """Whether the user already hosts `max_hosted_missions` missions: a new one stays on their
    device until they delete one. The app checks the same before sharing."""
    return hosted_missions(user) >= get_site_settings().max_hosted_missions


def hosting_subscription(user, at: datetime | None = None) -> Subscription | None:
    """The subscription that covers the user's missions at `at`: their active one, else a store
    one set to renew whose period ended less than RENEWAL_WAIT ago (its renewal may not have
    reached us yet)."""
    at = at or timezone.now()
    subscription = active_subscription(user, at=at)
    if subscription is not None:
        return subscription
    return (
        Subscription.objects.filter(
            user=user,
            kind=Subscription.Kind.SUBSCRIPTION,
            renews=True,
            starts_at__lte=at,
            expires_at__lte=at,
            expires_at__gt=at - RENEWAL_WAIT,
        )
        .order_by("-expires_at")
        .first()
    )


def covers_until(subscription: Subscription) -> datetime | None:
    """When a subscription stops covering missions: its end, plus RENEWAL_WAIT while it is set
    to renew."""
    if subscription.expires_at is None:
        return None
    wait = RENEWAL_WAIT if subscription.renews else timedelta(0)
    return subscription.expires_at + wait


def mission_seats(mission: Mission, at: datetime | None = None) -> int | None:
    """How many players the host's entitlement allows in this mission at `at`: the larger of
    their subscription's tier and the bound Op Pass's. None when neither covers it."""
    at = at or timezone.now()
    seats = []
    if mission.owner_id is not None:
        subscription = hosting_subscription(mission.owner, at=at)
        if subscription is not None:
            seats.append(tier_seats(subscription.plan))
    op_pass = covering_pass(mission, at)
    if op_pass is not None:
        seats.append(tier_seats(op_pass.plan))
    return max(seats, default=None)


def synced_seats(mission: Mission, at: datetime | None = None) -> dict:
    """The mission's seat fields as phones get them: its host's subscription tier's seats, and the
    Op Pass's on it with when the pass ends (the seats now: the larger of those still applying)."""
    at = at or timezone.now()
    subscription = (
        hosting_subscription(mission.owner, at=at) if mission.owner_id is not None else None
    )
    op_pass = covering_pass(mission, at)
    return {
        "plan_seats": tier_seats(subscription.plan) if subscription is not None else None,
        "pass_seats": tier_seats(op_pass.plan) if op_pass is not None else None,
        "pass_until": op_pass.expires_at if op_pass is not None else None,
    }


def cover_end(mission: Mission, at: datetime | None = None) -> datetime | None:
    """When the host's cover for this mission (their subscription, RENEWAL_WAIT past its period
    from a store, or the Op Pass bound to it) ends, as it stands at `at`: None when it never does
    (a lifetime grant). Only cover with a seat
    for every player counts: when an Op Pass that made room for more ends, a subscription too small
    for the players doesn't carry the mission on (the host removes players to start it again). When
    nothing covers it at `at`, when the last cover ended (`at` itself if it never had one)."""
    at = at or timezone.now()
    count = players(mission)
    ends = []
    if mission.owner_id is not None:
        subscription = hosting_subscription(mission.owner, at=at)
        if subscription is not None and tier_seats(subscription.plan) >= count:
            if subscription.expires_at is None:
                return None
            ends.append(covers_until(subscription))
    op_pass = covering_pass(mission, at)
    if op_pass is not None and tier_seats(op_pass.plan) >= count:
        ends.append(op_pass.expires_at)
    return max(ends, default=None) or _last_cover_end(mission, at)


def _last_cover_end(mission: Mission, at: datetime) -> datetime:
    """When the host's cover for this mission last ran out before `at`; `at` if it never had one."""
    ends = list(mission.op_passes.filter(expires_at__lte=at).values_list("expires_at", flat=True))
    if mission.owner_id is not None:
        ended = Subscription.objects.filter(
            user_id=mission.owner_id, kind=Subscription.Kind.SUBSCRIPTION, expires_at__lte=at
        )
        ends += [end for end in map(covers_until, ended) if end is not None and end <= at]
    return max(ends, default=at)


def compute_runs_until(mission: Mission, at: datetime | None = None) -> datetime | None:
    """When a started mission stops on its own: the earlier of going idle (its last activity plus
    `idle_end_hours`) and the end of its host's cover. None for a mission never started."""
    if mission.started_at is None or mission.last_activity_at is None:
        return None
    idle_end = mission.last_activity_at + idle_after()
    cover = cover_end(mission, at)
    return idle_end if cover is None else min(idle_end, cover)


def sharing_state(mission: Mission, at: datetime | None = None) -> str:
    """Whether the mission is running, or why not. Running means started, not ended, and before
    `runs_until`: the same synced fields the phones read, so they and the server always agree."""
    at = at or timezone.now()
    if mission.started_at is None:
        return NOT_STARTED
    if mission.ended_at is not None:
        return ENDED
    if mission.runs_until is None or at >= mission.runs_until:
        # Idle only when it stopped by going idle, and its cover still has room for everyone; else
        # its cover ran out (or ran out of room: a pass that made room ended).
        went_idle = (
            mission.runs_until is not None
            and mission.last_activity_at is not None
            and mission.runs_until >= mission.last_activity_at + idle_after()
        )
        seats = mission_seats(mission, at)
        return IDLE if went_idle and seats is not None and seats >= players(mission) else LAPSED
    return RUNNING


def is_running(mission: Mission, at: datetime | None = None) -> bool:
    return sharing_state(mission, at) == RUNNING


def run_stopped_at(mission: Mission, at: datetime | None = None) -> datetime | None:
    """When the mission's latest run stopped; None while running or if it never ran."""
    at = at or timezone.now()
    state = sharing_state(mission, at)
    if state == ENDED:
        return mission.ended_at
    if state in (IDLE, LAPSED):
        return mission.runs_until
    return None
