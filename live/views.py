"""HTTPS fallbacks for the live socket: send a position, and turn this phone's sharing off."""

import json
import time

from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import ApiError
from core.schema import error_responses
from missions.access import visible_mission_or_404
from missions.sharing import note_activity
from subscriptions.entitlements import can_share_live

from . import access, hooks, protocol
from .serializers import PositionSerializer
from .store import LiveUnavailable, Position, RateLimited, get_store


def _require_enabled():
    if not settings.LIVE_LOCATIONS_ENABLED:
        raise ApiError(protocol.LIVE_UNAVAILABLE, "Live locations are switched off.", 503)


def _store():
    try:
        return get_store()
    except LiveUnavailable:
        raise ApiError(protocol.LIVE_UNAVAILABLE, "Live locations are unavailable.", 503) from None


def _now_ms() -> int:
    return int(time.time() * 1000)


def _location_stopped(stopped_at) -> ApiError:
    return ApiError(
        protocol.LOCATION_STOPPED,
        "The mission's owner stopped everyone's location sharing. Turn sharing on again to share"
        " your location.",
        409,
        data={"stopped_at": protocol.iso(stopped_at)},
    )


class PositionView(APIView):
    @extend_schema(
        tags=["Live"],
        summary="Send this phone's live position to a mission",
        description=(
            "Same checks and rules as the live socket's `position` message. 204 when accepted."
            " A fix more than 30 seconds ahead of the server's clock is stored at the server's"
            " time."
            " 404 when not an active member, 409 `mission_not_running`, 409 `location_stopped`"
            " when the owner stopped everyone's location sharing at a time (`data.stopped_at`,"
            " the mission's `location_stopped_at`) this position's `ack_stop` isn't at or after"
            " (the position is dropped), 429 `rate_limited` when"
            " sending faster than once a second per mission, 503 `live_unavailable` when live"
            " locations are off or unavailable."
            " A `background` position (sent while the app is not in use) does not count as"
            " mission activity."
        ),
        request=PositionSerializer,
        responses={204: None, **error_responses(400, 401, 404, 409, 429, 503)},
    )
    def post(self, request, mission_id):
        _require_enabled()
        mission = visible_mission_or_404(request.user, mission_id)
        decision = can_share_live(request.user, mission)
        if not decision.allowed:
            hooks.wipe_stopped_mission(mission.pk)
        decision.raise_if_refused(409)
        data = request.data if isinstance(request.data, dict) else {}
        # The HTTP body is snake_case; the socket protocol's key is camelCase.
        fields = {k: v for k, v in data.items() if k != "ack_stop"}
        if "ack_stop" in data:
            fields["ackStop"] = data["ack_stop"]
        try:
            message = protocol.parse(json.dumps({**fields, "type": "position"}))
        except (protocol.BadMessage, TypeError, ValueError):
            raise serializers.ValidationError(
                {"non_field_errors": ["Not a valid position."]}
            ) from None
        if not access.stop_acknowledged(mission, message.ack_stop):
            raise _location_stopped(mission.location_stopped_at)
        if message.source == "live":
            note_activity([mission.pk])
        store = _store()
        now = _now_ms()
        position = Position(
            lat=message.lat,
            lon=message.lon,
            heading=message.heading,
            accuracy=message.accuracy,
            at=protocol.clamped_at(message, now),
            received_ms=now,
            source=message.source,
        )
        try:
            change = store.put(
                str(mission.id),
                request.user.public_id,
                str(request.session_obj.id),
                position,
                now,
            )
        except RateLimited:
            raise ApiError("rate_limited", "Sending positions too fast.", 429) from None
        stopped_at = access.current_stop(mission.pk)
        if not access.acknowledges(stopped_at, message.ack_stop):
            # The owner's stop committed (and its wipe ran) after the check: take this position
            # back rather than leave it shown.
            change = store.stop(
                str(mission.id), request.user.public_id, str(request.session_obj.id), _now_ms()
            )
            if change is not None:
                hooks.broadcast(str(mission.id), change)
            raise _location_stopped(stopped_at)
        if change is not None:
            hooks.broadcast(str(mission.id), change)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        tags=["Live"],
        summary="Stop sharing this phone's position in this mission",
        description=(
            "Clears the calling session's live position in this mission only and tells its"
            " members. Needs no subscription. 404 when not an active member, 503"
            " `live_unavailable` when live locations are off or unavailable."
        ),
        request=None,
        responses={204: None, **error_responses(401, 404, 503)},
    )
    def delete(self, request, mission_id):
        _require_enabled()
        mission = visible_mission_or_404(request.user, mission_id)
        change = _store().stop(
            str(mission.id), request.user.public_id, str(request.session_obj.id), _now_ms()
        )
        if change is not None:
            hooks.broadcast(str(mission.id), change)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ClearPositionView(APIView):
    @extend_schema(
        tags=["Live"],
        summary="Stop sharing this phone's position in every mission",
        description=(
            "Clears the calling session's live positions everywhere and tells each mission's"
            " members. Needs no subscription, so turning sharing off always works. 503"
            " `live_unavailable` when live locations are off or unavailable."
        ),
        request=None,
        responses={204: None, **error_responses(401, 503)},
    )
    def delete(self, request):
        _require_enabled()
        for mission_id, change in _store().clear_session(str(request.session_obj.id), _now_ms()):
            hooks.broadcast(mission_id, change)
        return Response(status=status.HTTP_204_NO_CONTENT)
