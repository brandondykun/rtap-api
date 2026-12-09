"""Ending access clears positions.

The lifecycle code (leaving, removal, mission deletion, ended sessions, the owner stopping
everyone's location sharing) calls these. Each one runs after the surrounding transaction commits
(so a rolled-back change clears nothing), does nothing while ``LIVE_LOCATIONS_ENABLED`` is off,
and never raises: a Redis or channel layer failure is logged, not allowed to break the operation
that called it. (The consumer's periodic access
re-check still closes such a phone within a minute.)

Phones are closed through the mission's group with a ``live.close`` message carrying ``missionId``
(and ``publicId`` for one person), which each consumer matches against its own connection. That
way a person's phone connected to a different mission is left alone.
"""

import logging
import time

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction

from . import protocol
from .store import Shown, get_store

logger = logging.getLogger(__name__)


def _run(step, *args):
    """Run ``step(*args)`` once the current transaction commits, if live locations are on."""
    if not settings.LIVE_LOCATIONS_ENABLED:
        return

    def run():
        try:
            step(*args)
        except Exception:
            logger.exception("Live location clean-up failed (%s)", step.__name__)

    transaction.on_commit(run)


def _send(group, message):
    async_to_sync(get_channel_layer().group_send)(group, message)


def _broadcast(mission_id, change):
    from .consumers import CHANGE_MESSAGE, mission_group

    if isinstance(change, Shown):
        message = protocol.position(change.public_id, change.position, int(time.time() * 1000))
    else:
        message = protocol.gone(change.public_id)
    _send(
        mission_group(mission_id),
        {"type": CHANGE_MESSAGE, "publicId": change.public_id, "message": message},
    )


def broadcast(mission_id, change):
    """Tell a mission's open phones about a store change (for callers outside the socket)."""
    _broadcast(mission_id, change)


def _close_mission_phones(mission_id, reason, public_id=None):
    from .consumers import CLOSE_MESSAGE, mission_group

    event = {
        "type": CLOSE_MESSAGE,
        "code": protocol.CLOSE_CODES[reason],
        "reason": reason,
        "missionId": str(mission_id),
    }
    if public_id is not None:
        event["publicId"] = public_id
    _send(mission_group(mission_id), event)


def member_left(mission_id, public_id):
    """The person left or was removed: clear their position, tell the others, close their phones."""
    _run(_member_left, str(mission_id), public_id)


def _member_left(mission_id, public_id):
    try:
        change = get_store().clear_member(mission_id, public_id)
        if change is not None:
            _broadcast(mission_id, change)
    finally:
        _close_mission_phones(mission_id, protocol.NOT_A_MEMBER, public_id)


def mission_ended(mission_id):
    """The mission was deleted: clear every position and close every phone on it."""
    _run(_mission_ended, str(mission_id))


def _mission_ended(mission_id):
    try:
        get_store().clear_mission(mission_id)
    finally:
        # Every phone closing is what makes the apps drop their teammates' markers.
        _close_mission_phones(mission_id, protocol.NOT_A_MEMBER)


def mission_stopped(mission_id):
    """The mission stopped running (ended, or went idle): clear every position, tell the
    mission's phones who is gone, then close them with ``mission_not_running``. Members stay
    members."""
    _run(_mission_stopped, str(mission_id))


def _mission_stopped(mission_id):
    try:
        for change in get_store().clear_mission(mission_id):
            _broadcast(mission_id, change)
    finally:
        _close_mission_phones(mission_id, protocol.MISSION_NOT_RUNNING)


def wipe_stopped_mission(mission_id):
    """A request found the mission not running: clear whatever positions it still holds (an
    idle mission is never ended by a request, so nothing else has wiped them). Does nothing
    while live locations are off; never raises."""
    if not settings.LIVE_LOCATIONS_ENABLED:
        return
    try:
        for change in get_store().clear_mission(str(mission_id)):
            _broadcast(str(mission_id), change)
    except Exception:
        logger.exception("Live location clean-up failed (wipe_stopped_mission)")


def locations_stopped(mission_id, stopped_at):
    """The owner stopped everyone's location sharing: clear every position, tell the mission's
    phones who is gone, then send each open phone ``location_stopped`` (they stay connected)."""
    _run(_locations_stopped, str(mission_id), stopped_at)


def _locations_stopped(mission_id, stopped_at):
    from .consumers import SEND_MESSAGE, mission_group

    try:
        for change in get_store().clear_mission(mission_id):
            _broadcast(mission_id, change)
    finally:
        # Sent even if clearing failed: the phones still learn to stop sending.
        _send(
            mission_group(mission_id),
            {
                "type": SEND_MESSAGE,
                "missionId": mission_id,
                "message": protocol.location_stopped(stopped_at),
            },
        )


def sessions_ended(session_ids):
    """These sessions were revoked: stop their phones' positions and close the phones."""
    ids = [str(session_id) for session_id in session_ids]
    if ids:
        _run(_sessions_ended, ids)


def _sessions_ended(session_ids):
    from .consumers import CLOSE_MESSAGE, session_group

    for session_id in session_ids:
        try:
            for mission_id, change in get_store().clear_session(
                session_id, int(time.time() * 1000)
            ):
                _broadcast(mission_id, change)
        except Exception:
            logger.exception("Clearing an ended session's positions failed")
        try:
            _send(
                session_group(session_id),
                {
                    "type": CLOSE_MESSAGE,
                    "code": protocol.CLOSE_CODES[protocol.SESSION_REVOKED],
                    "reason": protocol.SESSION_REVOKED,
                },
            )
        except Exception:
            logger.exception("Closing an ended session's phone failed")
