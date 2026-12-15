"""The live socket's messages and close codes.

From the app (JSON text frames):

- ``{"type": "auth", "token": "<access token>"}``: first, within 10 s of connecting.
- ``{"type": "position", "lat", "lon", "heading", "accuracy", "at"}``: lat -90..90, lon -180..180,
  heading null or 0 <= h < 360 (true degrees), accuracy >= 0 (m), ``at`` the fix time as an int
  (ms since epoch), optionally ``source`` ("live" or "background", default "live") and ``ackStop``
  (a string or null; the owner-stop time the sender has acknowledged; see ``location_stopped``). The
  socket always stores its positions as "live". A position more than 30 s ahead of the server's
  clock is stored with the server's now as its ``at`` (see ``clamped_at``), so a phone with a fast
  clock still shares.
- ``{"type": "stop"}``: sharing turned off on this phone; the connection stays open.

To the app:

- ``{"type": "snapshot", "members": [{publicId, lat, lon, heading, accuracy, ageMs, source}]}`` on
  joining.
- ``{"type": "position", publicId, lat, lon, heading, accuracy, ageMs, source}``.
- ``{"type": "gone", "publicId"}``.
- ``{"type": "location_stopped", "at": "<ISO 8601>"}``: the mission's owner stopped everyone's
  location sharing at ``at`` (the mission's synced ``location_stopped_at``). Sent to every open
  phone when it happens, and in answer to a position sent without ``ackStop`` at or after that
  time, which is dropped. The connection stays open either way.

``ageMs`` is the server's now minus when the server received that position (0 for a live update).

Anything else, or a message that fails validation, closes the socket with ``bad_message``.
"""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime

TOKEN_INVALID = "token_invalid"
SESSION_REVOKED = "session_revoked"
NOT_A_MEMBER = "not_a_member"
# No longer sent (members need no subscription); its close code stays reserved.
SUBSCRIPTION_REQUIRED = "subscription_required"
MISSION_NOT_RUNNING = "mission_not_running"
LIVE_UNAVAILABLE = "live_unavailable"
AUTH_TIMEOUT = "auth_timeout"
BAD_MESSAGE = "bad_message"
INTERNAL_ERROR = "internal_error"
# The account hasn't agreed to the current Terms and Privacy Policy.
TERMS_NEEDED = "terms_needed"
# Not a close reason: a message (and the HTTPS endpoint's 409 code).
LOCATION_STOPPED = "location_stopped"

# The websocket close code for each reason; the reason string is sent as the close reason.
CLOSE_CODES = {
    TOKEN_INVALID: 4001,
    SESSION_REVOKED: 4002,
    NOT_A_MEMBER: 4003,
    SUBSCRIPTION_REQUIRED: 4004,
    LIVE_UNAVAILABLE: 4005,
    AUTH_TIMEOUT: 4006,
    BAD_MESSAGE: 4007,
    # The server failed handling a message (database or Redis error); the app may reconnect.
    MISSION_NOT_RUNNING: 4008,
    TERMS_NEEDED: 4009,
    INTERNAL_ERROR: 1011,
}

MAX_FUTURE_MS = 30_000
SOURCES = ("live", "background")


class BadMessage(Exception):
    """The message isn't one the protocol allows."""


@dataclass(frozen=True)
class Auth:
    token: str


@dataclass(frozen=True)
class PositionIn:
    lat: float
    lon: float
    heading: float | None
    accuracy: float
    at: int
    source: str = "live"
    ack_stop: str | None = None


@dataclass(frozen=True)
class Stop:
    pass


Message = Auth | PositionIn | Stop


def _number(data, name, low=-math.inf, high=math.inf, high_open=False):
    value = data.get(name)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise BadMessage
    if value < low or value > high or (high_open and value == high):
        raise BadMessage
    return float(value)


def parse(text) -> Message:
    """Parse one text frame, raising BadMessage when it isn't valid."""
    if not isinstance(text, str):
        raise BadMessage
    try:
        data = json.loads(text)
    except ValueError:
        raise BadMessage from None
    if not isinstance(data, dict):
        raise BadMessage
    kind = data.get("type")
    if kind == "auth":
        token = data.get("token")
        if not isinstance(token, str):
            raise BadMessage
        return Auth(token)
    if kind == "stop":
        return Stop()
    if kind == "position":
        if "heading" not in data:
            raise BadMessage
        heading = (
            None if data["heading"] is None else _number(data, "heading", 0, 360, high_open=True)
        )
        at = data.get("at")
        if type(at) is not int:
            raise BadMessage
        source = data.get("source", "live")
        if source not in SOURCES:
            raise BadMessage
        ack_stop = data.get("ackStop")
        if ack_stop is not None and not isinstance(ack_stop, str):
            raise BadMessage
        return PositionIn(
            lat=_number(data, "lat", -90, 90),
            lon=_number(data, "lon", -180, 180),
            heading=heading,
            accuracy=_number(data, "accuracy", 0),
            at=at,
            source=source,
            ack_stop=ack_stop,
        )
    raise BadMessage


def clamped_at(message: PositionIn, now_ms) -> int:
    """The fix time to store: as sent, or the server's now when beyond the allowed clock skew."""
    return now_ms if message.at > now_ms + MAX_FUTURE_MS else message.at


def member(public_id, position, now_ms) -> dict:
    """A person's shown position as the app receives it (without the message type)."""
    return {
        "publicId": public_id,
        "lat": position.lat,
        "lon": position.lon,
        "heading": position.heading,
        "accuracy": position.accuracy,
        "ageMs": max(now_ms - position.received_ms, 0),
        "source": position.source,
    }


def snapshot(members) -> dict:
    return {"type": "snapshot", "members": members}


def position(public_id, position, now_ms) -> dict:
    return {"type": "position", **member(public_id, position, now_ms)}


def gone(public_id) -> dict:
    return {"type": "gone", "publicId": public_id}


def iso(at: datetime) -> str:
    """A time as the app reads it: ISO 8601 in UTC with a ``Z``, as the API's serializers write."""
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def location_stopped(at: datetime) -> dict:
    return {"type": LOCATION_STOPPED, "at": iso(at)}
