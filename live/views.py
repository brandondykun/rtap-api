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
from subscriptions.access import require_subscription

from . import hooks, protocol
from .serializers import PositionSerializer
from .store import Position, RateLimited, get_store


def _require_enabled():
    if not settings.LIVE_LOCATIONS_ENABLED:
        raise ApiError(protocol.LIVE_UNAVAILABLE, "Live locations are switched off.", 503)


def _now_ms() -> int:
    return int(time.time() * 1000)


class PositionView(APIView):
    @extend_schema(
        tags=["Live"],
        summary="Send this phone's live position to a mission",
        description=(
            "Same checks and rules as the live socket's `position` message. 204 when accepted,"
            " and also when the fix is more than 30 seconds ahead of the server's clock (ignored)."
            " 404 when not an active member, 403 `subscription_required`, 429 `rate_limited` when"
            " sending faster than once a second per mission, 503 `live_unavailable` when live"
            " locations are off."
        ),
        request=PositionSerializer,
        responses={204: None, **error_responses(400, 401, 403, 404, 429, 503)},
    )
    def post(self, request, mission_id):
        _require_enabled()
        mission = visible_mission_or_404(request.user, mission_id)
        require_subscription(request.user)
        data = request.data if isinstance(request.data, dict) else {}
        try:
            message = protocol.parse(json.dumps({**data, "type": "position"}))
        except (protocol.BadMessage, TypeError, ValueError):
            raise serializers.ValidationError(
                {"non_field_errors": ["Not a valid position."]}
            ) from None
        now = _now_ms()
        if protocol.is_future(message, now):
            return Response(status=status.HTTP_204_NO_CONTENT)
        position = Position(
            lat=message.lat,
            lon=message.lon,
            heading=message.heading,
            accuracy=message.accuracy,
            at=message.at,
            received_ms=now,
        )
        try:
            change = get_store().put(
                str(mission.id),
                request.user.public_id,
                str(request.session_obj.id),
                position,
                now,
            )
        except RateLimited:
            raise ApiError("rate_limited", "Sending positions too fast.", 429) from None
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
            " `live_unavailable` when live locations are off."
        ),
        request=None,
        responses={204: None, **error_responses(401, 503)},
    )
    def delete(self, request):
        _require_enabled()
        for mission_id, change in get_store().clear_session(str(request.session_obj.id), _now_ms()):
            hooks.broadcast(mission_id, change)
        return Response(status=status.HTTP_204_NO_CONTENT)
