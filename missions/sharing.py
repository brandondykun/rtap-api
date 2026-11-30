"""Starting and ending a mission's sharing.

The host starts a mission to share it and ends it when done. Ending keeps everything (map,
members, history), so starting it again picks up where it left off. A host runs one mission at
a time. A started mission carries `runs_until`, when it stops on its own (idle, or the host's
cover ending): synced, so members' phones know whether it runs without asking. This module keeps
it current: Start, activity, and any change to the host's subscription or Op Pass rewrite it.

Starting needs the host's subscription or an Op Pass to cover every active member. When the
subscription doesn't, an unused Op Pass big enough is bound to the mission and its clock starts;
a bound pass never moves to another mission.
"""

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core.exceptions import ApiError
from subscriptions import entitlements
from subscriptions.models import Subscription

from .access import lock_owned_mission_or_error
from .models import Mission

# Activity moves last_activity_at (and runs_until) forward at most this often (uploads, live
# positions), so a running mission's synced row changes at most hourly: it goes idle 23 to 24 hours
# after it was last used.
ACTIVITY_STEP = timedelta(hours=1)


def running_mission_of(host: User, at: datetime, *, exclude=None) -> Mission | None:
    """Another mission of the host's that is running at `at`."""
    candidates = Mission.objects.filter(
        owner=host,
        deleted_at__isnull=True,
        started_at__isnull=False,
        ended_at__isnull=True,
        runs_until__gt=at,
    ).exclude(pk=exclude)
    return next((m for m in candidates if entitlements.is_running(m, at)), None)


def _pass_to_bind(host: User, players: int) -> Subscription | None:
    """The host's smallest unused Op Pass that fits `players`."""
    fitting = [
        p for p in entitlements.unused_passes(host) if entitlements.tier_seats(p.plan) >= players
    ]
    return min(fitting, key=lambda p: entitlements.tier_seats(p.plan), default=None)


def _bind(op_pass: Subscription, mission: Mission, at: datetime) -> None:
    op_pass.mission = mission
    op_pass.starts_at = at
    op_pass.expires_at = at + entitlements.op_pass_length()
    op_pass.save(update_fields=["mission", "starts_at", "expires_at"])


def _no_entitlement(mission: Mission) -> ApiError:
    if mission.op_passes.exists():
        detail = (
            "This mission's Op Pass has run out. Subscribe, or use another Op Pass, to start it"
            " again."
        )
    else:
        detail = "Starting a mission needs a subscription or an Op Pass."
    return ApiError("no_entitlement", detail, 403)


def start_mission(host: User, mission_id) -> Mission:
    """Start (or restart) sharing the host's mission. Already running: nothing changes.

    Refuses with 404/403 `not_mission_owner` (not theirs), 409 `other_mission_running` (data:
    the running mission's id and name), 403 `no_entitlement`, or 403 `over_seat_cap` (data:
    `players` and `seats`)."""
    with transaction.atomic():
        # The host's row first, so two starts at once can't both pass the one-mission rule.
        User.objects.select_for_update().filter(pk=host.pk).first()
        mission = lock_owned_mission_or_error(host, mission_id)
        now = timezone.now()
        if entitlements.is_running(mission, now):
            return mission
        other = running_mission_of(host, now, exclude=mission.pk)
        if other is not None:
            raise ApiError(
                "other_mission_running",
                f'"{other.name}" is already running. End it first, then start this one.',
                409,
                data={"mission_id": str(other.pk), "name": other.name},
            )
        players = entitlements.players(mission)
        seats = entitlements.mission_seats(mission, now)
        if seats is None or seats < players:
            op_pass = _pass_to_bind(host, players)
            if op_pass is not None:
                _bind(op_pass, mission, now)
                seats = entitlements.mission_seats(mission, now)
        if seats is None:
            raise _no_entitlement(mission)
        if seats < players:
            raise ApiError(
                "over_seat_cap",
                f"This mission has {players} players and your plan allows {seats}. Remove"
                " players or upgrade, then start it.",
                403,
                data={"players": players, "seats": seats},
            )
        mission.started_at = now
        mission.ended_at = None
        mission.last_activity_at = now
        mission.runs_until = entitlements.compute_runs_until(mission, now)
        mission.save(update_fields=["started_at", "ended_at", "last_activity_at", "runs_until"])
        return mission


def end_mission(host: User, mission_id) -> Mission:
    """Stop sharing the host's mission; everything in it stays. Not running: nothing changes."""
    with transaction.atomic():
        mission = lock_owned_mission_or_error(host, mission_id)
        if mission.started_at is not None and mission.ended_at is None:
            mission.ended_at = timezone.now()
            mission.save(update_fields=["ended_at"])
        return mission


def note_activity(mission_ids, at: datetime | None = None) -> None:
    """An upload or live connection used these missions: keep the running ones from going idle.
    Written at most once an hour per mission; a mission already stopped or ended stays so."""
    if not mission_ids:
        return
    at = at or timezone.now()
    due = Mission.objects.filter(
        pk__in=list(mission_ids),
        started_at__isnull=False,
        ended_at__isnull=True,
        runs_until__gt=at,
        last_activity_at__lte=at - ACTIVITY_STEP,
    )
    for mission in due:
        mission.last_activity_at = at
        mission.runs_until = entitlements.compute_runs_until(mission, at)
        mission.save(update_fields=["last_activity_at", "runs_until"])


def host_cover_changed(host_id) -> None:
    """The host's subscription or an Op Pass of theirs changed: their started missions'
    `runs_until` follows (a renewal extends it, an end brings it forward, a new grant can restart a
    lapsed run)."""
    at = timezone.now()
    missions = Mission.objects.filter(
        owner_id=host_id, started_at__isnull=False, ended_at__isnull=True, deleted_at__isnull=True
    )
    for mission in missions:
        runs_until = entitlements.compute_runs_until(mission, at)
        if runs_until != mission.runs_until:
            mission.runs_until = runs_until
            mission.save(update_fields=["runs_until"])


def end_idle_missions(at: datetime | None = None) -> int:
    """Record the end of every mission that went idle: ended_at is when it went idle. Only
    tidies the history; an idle mission already counts as not running. Returns how many."""
    at = at or timezone.now()
    ended = 0
    stopped = Mission.objects.filter(
        started_at__isnull=False, ended_at__isnull=True, runs_until__lte=at
    )
    for mission in stopped:
        if entitlements.sharing_state(mission, at) != entitlements.IDLE:
            continue
        ended += Mission.objects.filter(pk=mission.pk, ended_at__isnull=True).update(
            ended_at=mission.runs_until
        )
    return ended


def sharing_status(mission: Mission, at: datetime | None = None) -> dict:
    """What the app shows about a mission's sharing (MissionSharingSerializer)."""
    at = at or timezone.now()
    state = entitlements.sharing_state(mission, at)
    op_pass = entitlements.covering_pass(mission, at)
    return {
        "state": state,
        "running": state == entitlements.RUNNING,
        "started_at": mission.started_at,
        "ended_at": mission.ended_at,
        "runs_until": mission.runs_until if state == entitlements.RUNNING else None,
        "players": entitlements.players(mission),
        "seats": entitlements.mission_seats(mission, at),
        "op_pass_expires_at": op_pass.expires_at if op_pass is not None else None,
    }
