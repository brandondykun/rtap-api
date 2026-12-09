"""Starting and ending a mission's sharing.

The host starts a mission to share it and ends it when done. Ending keeps everything (map,
members, history), so starting it again picks up where it left off. A host runs one mission at
a time. A started mission carries `runs_until`, when it stops on its own (idle, or the host's
cover ending): synced, so members' phones know whether it runs without asking. This module keeps
it current: Start, activity, and any change to the host's subscription or Op Pass rewrite it.

Starting needs the host's subscription or an Op Pass to cover every active member. An Op Pass is
only ever used when the host names it (Start with one, or add one to a running mission), so they
always know when its clock starts: the server never picks one for them. A running mission can
take a bigger pass (more seats) at any time. A bound pass never moves to another
mission. Only cover with a seat for every player keeps a mission running (see
`entitlements.cover_end`), so when players join or leave, `players_changed` moves `runs_until`.
"""

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core.exceptions import ApiError
from live import hooks as live_hooks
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


def _has_pass_that_fits(host: User, players: int) -> bool:
    return any(entitlements.tier_seats(p.plan) >= players for p in entitlements.unused_passes(host))


SEAT_FIELDS = ["plan_seats", "pass_seats", "pass_until"]


def _set_seats(mission: Mission, at: datetime) -> bool:
    """Write the mission's synced seat fields; whether any changed (save them with SEAT_FIELDS)."""
    changed = False
    for field, value in entitlements.synced_seats(mission, at).items():
        if getattr(mission, field) != value:
            setattr(mission, field, value)
            changed = True
    return changed


def _bind(op_pass: Subscription, mission: Mission, at: datetime) -> None:
    op_pass.mission = mission
    op_pass.starts_at = at
    op_pass.expires_at = at + entitlements.op_pass_length()
    op_pass.save(update_fields=["mission", "starts_at", "expires_at"])


def _chosen_pass(host: User, op_pass_id) -> Subscription:
    """The host's unused Op Pass they picked, locked; 409 `op_pass_unavailable` when it isn't one
    (not theirs, already used, or refunded)."""
    op_pass = (
        entitlements.unused_passes(host).select_for_update().filter(pk=op_pass_id).first()
        if op_pass_id is not None
        else None
    )
    if op_pass is None:
        raise ApiError(
            "op_pass_unavailable",
            "That Op Pass can't be used: it's already been used, or isn't yours. Pick another,"
            " then try again.",
            409,
        )
    return op_pass


def _over_seat_cap(players: int, seats: int) -> ApiError:
    return ApiError(
        "over_seat_cap",
        f"This mission has {players} players and your plan allows {seats}. Remove"
        " players, use a bigger Op Pass, or upgrade, then start it.",
        403,
        data={"players": players, "seats": seats},
    )


def _no_entitlement(mission: Mission) -> ApiError:
    if mission.op_passes.exists():
        detail = (
            "This mission's Op Pass has run out. Subscribe, or use another Op Pass, to start it"
            " again."
        )
    else:
        detail = "Starting a mission needs a subscription or an Op Pass."
    return ApiError("no_entitlement", detail, 403)


def start_mission(host: User, mission_id, op_pass_id=None) -> Mission:
    """Start (or restart) sharing the host's mission. Already running: nothing changes.
    `op_pass_id`: the host's unused Op Pass to start it with, bound whatever else covers it.
    Without one, only what already covers it (the subscription, or a pass already on it) counts.

    Refuses with 404/403 `not_mission_owner` (not theirs), 409 `other_mission_running` (data:
    the running mission's id and name), 409 `op_pass_unavailable` (the pass picked can't be
    used), 409 `op_pass_needed` (nothing covers it without one of their unused passes: pick
    one), 403 `no_entitlement`, or 403 `over_seat_cap` (data: `players` and `seats`)."""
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
        if op_pass_id is not None:
            chosen = _chosen_pass(host, op_pass_id)
            chosen_seats = entitlements.tier_seats(chosen.plan)
            if chosen_seats < players:
                raise _over_seat_cap(players, chosen_seats)
            _bind(chosen, mission, now)
        seats = entitlements.mission_seats(mission, now)
        if (seats is None or seats < players) and _has_pass_that_fits(host, players):
            raise ApiError(
                "op_pass_needed",
                "Pick the Op Pass to start this mission with: its 72 hours start when you do.",
                409,
            )
        if seats is None:
            raise _no_entitlement(mission)
        if seats < players:
            raise _over_seat_cap(players, seats)
        mission.started_at = now
        mission.ended_at = None
        mission.sync_only = False
        mission.last_activity_at = now
        mission.runs_until = entitlements.compute_runs_until(mission, now)
        _set_seats(mission, now)
        mission.save(
            update_fields=[
                "started_at",
                "ended_at",
                "sync_only",
                "last_activity_at",
                "runs_until",
                *SEAT_FIELDS,
            ]
        )
        return mission


def add_op_pass(host: User, mission_id, op_pass_id) -> Mission:
    """Use one of the host's unused Op Passes on their running mission for more seats: it is
    bound to the mission and its clock starts now.

    Refuses with 404/403 `not_mission_owner`, 409 `mission_not_running` (start it with the pass
    instead), 409 `op_pass_unavailable`, or 409 `op_pass_too_small` (data: the pass's `seats` and
    the mission's `seats` now): it has to add seats."""
    with transaction.atomic():
        mission = lock_owned_mission_or_error(host, mission_id)
        now = timezone.now()
        if not entitlements.is_running(mission, now):
            raise ApiError(
                entitlements.MISSION_NOT_RUNNING,
                "This mission isn't running. Start it with the Op Pass instead.",
                409,
            )
        op_pass = _chosen_pass(host, op_pass_id)
        seats = entitlements.mission_seats(mission, now) or 0
        pass_seats = entitlements.tier_seats(op_pass.plan)
        if pass_seats <= seats:
            raise ApiError(
                "op_pass_too_small",
                f"That Op Pass allows {pass_seats} players, and this mission already has room for"
                f" {seats}. Pick a bigger one.",
                409,
                data={"pass_seats": pass_seats, "seats": seats},
            )
        _bind(op_pass, mission, now)
        mission.runs_until = entitlements.compute_runs_until(mission, now)
        _set_seats(mission, now)
        mission.save(update_fields=["runs_until", *SEAT_FIELDS])
        return mission


def players_changed(mission_id) -> None:
    """Someone joined or left a running mission: only cover with a seat for each player counts
    (a subscription too small for the players doesn't carry the mission past its Op Pass), so its
    `runs_until` follows. A mission that has stopped stays stopped: its host starts it again."""
    at = timezone.now()
    mission = Mission.objects.filter(
        pk=mission_id,
        started_at__isnull=False,
        ended_at__isnull=True,
        deleted_at__isnull=True,
        runs_until__gt=at,
    ).first()
    if mission is None:
        return
    runs_until = entitlements.compute_runs_until(mission, at)
    if runs_until != mission.runs_until:
        mission.runs_until = runs_until
        mission.save(update_fields=["runs_until"])


def end_mission(host: User, mission_id) -> Mission:
    """Stop sharing the host's mission; everything in it stays. Not running: nothing changes."""
    with transaction.atomic():
        mission = lock_owned_mission_or_error(host, mission_id)
        if mission.started_at is not None and mission.ended_at is None:
            mission.ended_at = timezone.now()
            mission.save(update_fields=["ended_at"])
            live_hooks.mission_stopped(mission.pk)
        return mission


def stop_locations(host: User, mission_id) -> Mission:
    """Stop everyone's location sharing in the host's mission, running or not: stamps
    `location_stopped_at` (synced), wipes every stored position and tells the open phones. A
    phone's positions are refused until it acknowledges that time. 404/403 `not_mission_owner`."""
    with transaction.atomic():
        mission = lock_owned_mission_or_error(host, mission_id)
        now = timezone.now()
        # Whole milliseconds: the app echoes it back through a JS Date, which keeps no more, and
        # an ack must compare equal to count.
        mission.location_stopped_at = now.replace(microsecond=now.microsecond // 1000 * 1000)
        mission.save(update_fields=["location_stopped_at"])
        live_hooks.locations_stopped(mission.pk, mission.location_stopped_at)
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
    lapsed run), and every started mission's seats (an ended one's too: members still see them).
    Any of their missions stamped `uncovered_since` that is paid for again
    (`entitlements.is_paid_for`) is cleared at once, without waiting for the daily sweep."""
    at = timezone.now()
    stamped = Mission.objects.filter(
        owner_id=host_id, deleted_at__isnull=True, uncovered_since__isnull=False
    )
    for mission in stamped:
        if entitlements.is_paid_for(mission, at):
            Mission.objects.filter(pk=mission.pk).update(uncovered_since=None)
    missions = Mission.objects.filter(
        owner_id=host_id, started_at__isnull=False, deleted_at__isnull=True
    )
    for mission in missions:
        fields = []
        if mission.ended_at is None:
            runs_until = entitlements.compute_runs_until(mission, at)
            if runs_until != mission.runs_until:
                mission.runs_until = runs_until
                fields.append("runs_until")
        if _set_seats(mission, at):
            fields += SEAT_FIELDS
        if fields:
            mission.save(update_fields=fields)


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
        changed = Mission.objects.filter(pk=mission.pk, ended_at__isnull=True).update(
            ended_at=mission.runs_until
        )
        if changed:
            live_hooks.mission_stopped(mission.pk)
        ended += changed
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
        "location_stopped_at": mission.location_stopped_at,
        "players": entitlements.players(mission),
        "seats": entitlements.mission_seats(mission, at),
        "op_pass_expires_at": op_pass.expires_at if op_pass is not None else None,
        "op_pass_plan": op_pass.plan if op_pass is not None else None,
        "op_pass_ends_sharing": (
            state == entitlements.RUNNING
            and op_pass is not None
            and entitlements.cover_end(mission, at) == op_pass.expires_at
        ),
    }
