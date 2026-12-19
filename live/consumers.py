"""The live socket: ``/ws/v1/live/?mission=<mission id>``.

The app's messages and the close codes are in ``live.protocol``. A connection goes:

1. Accepted, then closed with ``live_unavailable`` unless ``LIVE_LOCATIONS_ENABLED`` and Redis
   (``REDIS_URL``) is configured.
2. The first message must be ``auth`` within ``AUTH_TIMEOUT_S`` (else ``auth_timeout``). It is
   checked by ``live.access.check``; a refusal closes with its reason.
3. Joined: the consumer joins the mission and session groups, sends the snapshot, and from then on
   re-checks access every ``RECHECK_S`` and on each position, and sweeps the mission's positions
   every ``SWEEP_S`` (that sweep is what reports ``gone`` once a person's last phone expires).
4. Leaving: how this phone's position goes depends on why the connection ended, and any change
   is broadcast.

   - Stopped (deleted; a second phone updated within 60 s takes the marker, else ``gone``): an
     explicit ``stop`` message (the connection stays open), and every close that ends the phone's
     access (``ACCESS_ENDED``): a re-check or a position's check refusing (``terms_needed``
     included), and a ``live.close``
     from the lifecycle hooks (member left, mission ended, session revoked), which also clear the
     store themselves.
   - Released (``LiveStore.release``): the app disconnecting or the connection dropping
     (app backgrounded or closed, signal lost, ping timeout), and server closes that don't end
     access (``bad_message``, ``internal_error``). A second phone updated within 60 s takes the
     marker at once; otherwise the position stays, so teammates see it go silent after 60 s and
     ``gone`` once it expires after 24 hours (reported by the sweep).
   - Nothing to clear: closes before the phone authenticated (``live_unavailable``,
     ``auth_timeout``, an auth refusal).

Channel layer groups and their messages:

- ``live.mission.<mission_id>``: ``{"type": "live.change", "publicId": str, "message": dict}``,
  a change to one person's marker; ``message`` is the protocol ``position`` or ``gone`` message.
  Each consumer drops changes for its own person, so a phone never sees its own account.
- ``live.session.<session_id>``: ``{"type": "live.close", "code": int, "reason": str}`` closes
  that phone's connection with the given close code and reason (e.g. when its session ends or
  the member leaves the mission). Also sent to a mission group with ``missionId`` and optionally
  ``publicId``: only phones of that mission (and person) close.
- ``live.mission.<mission_id>`` also carries ``{"type": "live.send", "missionId": str,
  "message": dict}``: a protocol message every phone of that mission is sent as is (the owner's
  ``location_stopped``).

The owner's stop: access keeps the mission's ``location_stopped_at`` on the grant (read at connect
and on every re-check, so on every position). While it is set, a position whose ``ackStop`` isn't
at or after it is dropped and answered with ``location_stopped``; the connection stays open.
"""

import asyncio
import dataclasses
import logging
import time
import uuid
from urllib.parse import parse_qs

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings

from accounts.terms import needs_terms

from . import access, protocol
from .store import LiveUnavailable, Position, RateLimited, Shown, get_store

AUTH_TIMEOUT_S = 10
RECHECK_S = 60
SWEEP_S = 10

# Closing for one of these ends the phone's access: its position is stopped, not released.
ACCESS_ENDED = frozenset(
    {
        protocol.TOKEN_INVALID,
        protocol.SESSION_REVOKED,
        protocol.NOT_A_MEMBER,
        protocol.SUBSCRIPTION_REQUIRED,
        protocol.MISSION_NOT_RUNNING,
        # Behind on the Terms: the gate covers the app, so the person can't stop sharing there.
        protocol.TERMS_NEEDED,
    }
)

CHANGE_MESSAGE = "live.change"
CLOSE_MESSAGE = "live.close"
SEND_MESSAGE = "live.send"

logger = logging.getLogger(__name__)


def now_ms() -> int:
    return int(time.time() * 1000)


def mission_group(mission_id) -> str:
    return f"live.mission.{mission_id}"


def session_group(session_id) -> str:
    return f"live.session.{session_id}"


def _store_call(method):
    # Not thread-sensitive: Redis calls needn't queue behind the ORM's single thread.
    return sync_to_async(method, thread_sensitive=False)


def _mission_id(scope) -> str | None:
    """The mission id from the query string, normalised; None when missing or not a UUID."""
    values = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("mission", [])
    try:
        return str(uuid.UUID(values[0])) if values else None
    except ValueError:
        return None


class LiveConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.grant = None
        self.store = None
        self.closing = False
        self.ending = False
        self.left = False
        self.tasks = []
        self.mission_id = _mission_id(self.scope)
        await self.accept()
        if not settings.LIVE_LOCATIONS_ENABLED:
            await self._close(protocol.LIVE_UNAVAILABLE)
            return
        try:
            self.store = get_store()
        except LiveUnavailable:
            logger.error("LIVE_LOCATIONS_ENABLED is on but REDIS_URL is unset")
            await self._close(protocol.LIVE_UNAVAILABLE)
            return
        self._start(self._auth_timeout())

    async def disconnect(self, code):
        self.closing = True
        self._cancel_tasks()
        await self._leave()

    async def receive(self, text_data=None, bytes_data=None):
        if self.closing:
            return
        try:
            await self._handle(text_data)
        except Exception:
            # Close through _close so this phone still leaves its groups and releases.
            logger.exception("Live message handling failed")
            await self._close(protocol.INTERNAL_ERROR)

    async def _handle(self, text_data):
        try:
            message = protocol.parse(text_data)
        except protocol.BadMessage:
            await self._close(protocol.BAD_MESSAGE)
            return
        if self.grant is None:
            if isinstance(message, protocol.Auth):
                await self._authenticate(message.token)
            else:
                await self._close(protocol.BAD_MESSAGE)
        elif isinstance(message, protocol.PositionIn):
            await self._position(message)
        elif isinstance(message, protocol.Stop):
            await self._stop()
        else:
            await self._close(protocol.BAD_MESSAGE)

    # Channel layer messages

    async def live_change(self, event):
        if self.closing or event["publicId"] == self.grant.public_id:
            return
        await self.send_json(event["message"])

    async def live_close(self, event):
        # Sent to a mission group, a close can name the mission and one person it is meant for.
        if event.get("missionId", self.mission_id) != self.mission_id:
            return
        if event.get("publicId", self.grant.public_id) != self.grant.public_id:
            return
        await self._close(event["reason"], code=event["code"])

    async def live_send(self, event):
        if self.closing or event["missionId"] != self.mission_id:
            return
        await self.send_json(event["message"])

    # Steps

    async def _authenticate(self, token):
        self._cancel_tasks()
        result = await database_sync_to_async(access.check)(token, self.mission_id)
        if self.closing:
            # The socket closed while access was checked: join nothing, send nothing.
            return
        if isinstance(result, access.Refused):
            await self._close(result.reason)
            return
        # Join before reading the snapshot so no change falls between the two; group messages
        # wait until this handler returns, so the snapshot still goes first.
        await self.channel_layer.group_add(mission_group(self.mission_id), self.channel_name)
        await self.channel_layer.group_add(session_group(result.session_id), self.channel_name)
        if self.closing:
            await self._discard_groups(result)
            return
        self.grant = result
        now = now_ms()
        shown = await _store_call(self.store.snapshot)(self.mission_id, now)
        members = [
            protocol.member(change.public_id, change.position, now)
            for change in shown
            if change.public_id != result.public_id
        ]
        await self.send_json(protocol.snapshot(members))
        self._start(self._recheck_loop())
        self._start(self._sweep_loop())

    async def _position(self, message):
        if await self._recheck():
            return
        stopped_at = self.grant.stopped_at
        if not access.acknowledges(stopped_at, message.ack_stop):
            # The owner stopped everyone's sharing and this phone hasn't acknowledged it yet.
            await self.send_json(protocol.location_stopped(stopped_at))
            return
        now = now_ms()
        position = Position(
            lat=message.lat,
            lon=message.lon,
            heading=message.heading,
            accuracy=message.accuracy,
            at=protocol.clamped_at(message, now),
            received_ms=now,
            source="live",
        )
        grant = self.grant
        if self.closing:
            return
        try:
            change = await _store_call(self.store.put)(
                self.mission_id, grant.public_id, grant.session_id, position, now
            )
        except RateLimited:
            return
        if self.closing and self.ending:
            # A re-check ended access while the put ran, so its stop may have come first: stop
            # again rather than leave this position stored or broadcast.
            await self._stop()
            return
        stopped_at = await database_sync_to_async(access.current_stop)(self.mission_id)
        if not access.acknowledges(stopped_at, message.ack_stop):
            # The owner's stop committed (and its wipe ran) after the check: take this position
            # back rather than leave it shown, and tell the phone.
            self.grant = dataclasses.replace(self.grant, stopped_at=stopped_at)
            await self._stop()
            await self.send_json(protocol.location_stopped(stopped_at))
            return
        await self._broadcast([change], now)

    async def _stop(self):
        now = now_ms()
        grant = self.grant
        change = await _store_call(self.store.stop)(
            self.mission_id, grant.public_id, grant.session_id, now
        )
        await self._broadcast([change], now)

    async def _recheck(self) -> bool:
        """Re-check access, closing on a refusal; True when it closed."""
        grant = self.grant
        result = await database_sync_to_async(access.recheck)(
            grant.session_id, grant.user.pk, self.mission_id
        )
        if isinstance(result, access.Allowed):
            if result.stopped_at != grant.stopped_at:
                self.grant = dataclasses.replace(grant, stopped_at=result.stopped_at)
            return False
        await self._close(result.reason)
        return True

    async def _broadcast(self, changes, now):
        for change in changes:
            if change is None:
                continue
            if isinstance(change, Shown):
                message = protocol.position(change.public_id, change.position, now)
            else:
                message = protocol.gone(change.public_id)
            await self.channel_layer.group_send(
                mission_group(self.mission_id),
                {"type": CHANGE_MESSAGE, "publicId": change.public_id, "message": message},
            )

    async def _leave(self):
        """Stop (access ended) or release this phone's position, broadcast the result and leave
        the groups (once)."""
        if self.grant is None or self.left:
            return
        self.left = True
        grant = self.grant
        try:
            # Behind on the Terms, however the connection ended: the gate covers the app, so the
            # person can't stop sharing there, and the position goes rather than stay 24 hours.
            ending = self.ending or await self._behind(grant.user)
            leave = self.store.stop if ending else self.store.release
            now = now_ms()
            change = await _store_call(leave)(
                self.mission_id, grant.public_id, grant.session_id, now
            )
            await self._broadcast([change], now)
        finally:
            await self._discard_groups(grant)

    async def _behind(self, user) -> bool:
        """Whether the account is behind on the Terms; a failed check counts as not (release)."""
        try:
            return await database_sync_to_async(needs_terms)(user)
        except Exception:
            logger.exception("Checking a closed live phone's Terms failed")
            return False

    async def _discard_groups(self, grant):
        await self.channel_layer.group_discard(mission_group(self.mission_id), self.channel_name)
        await self.channel_layer.group_discard(session_group(grant.session_id), self.channel_name)

    async def _close(self, reason, code=None):
        if self.closing:
            return
        self.closing = True
        self.ending = reason in ACCESS_ENDED
        self._cancel_tasks()
        try:
            await self._leave()
        except Exception:
            logger.exception("Leaving a closed live phone's position failed")
        finally:
            await self.close(code=code or protocol.CLOSE_CODES[reason], reason=reason)

    # Timers

    def _start(self, coroutine):
        self.tasks.append(asyncio.create_task(coroutine))

    def _cancel_tasks(self):
        current = asyncio.current_task()
        for task in self.tasks:
            if task is not current:
                task.cancel()
        self.tasks = []

    async def _auth_timeout(self):
        await asyncio.sleep(AUTH_TIMEOUT_S)
        await self._close(protocol.AUTH_TIMEOUT)

    async def _recheck_loop(self):
        while not self.closing:
            await asyncio.sleep(RECHECK_S)
            try:
                if await self._recheck():
                    return
            except Exception:
                logger.exception("Live access re-check failed")

    async def _sweep_loop(self):
        while not self.closing:
            await asyncio.sleep(SWEEP_S)
            try:
                now = now_ms()
                changes = await _store_call(self.store.sweep)(self.mission_id, now)
                await self._broadcast(changes, now)
            except Exception:
                logger.exception("Live sweep failed")
