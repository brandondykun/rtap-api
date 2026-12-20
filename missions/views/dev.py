"""Development-only sharing helpers. Every endpoint here is 404 unless SUBSCRIPTION_TEST_GRANTS
is on (never in production)."""

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.response import Response

from core.schema import error_responses
from missions import dev, sharing
from missions.access import lock_owned_mission_or_error
from missions.cover import sweep_uncovered
from missions.serializers import DevFillSeatsSerializer, MissionSharingSerializer
from subscriptions.views import DevOnlyView


def _status(mission) -> Response:
    return Response(MissionSharingSerializer(sharing.sharing_status(mission)).data)


class DevIdleView(DevOnlyView):
    @extend_schema(
        tags=["Missions"],
        summary="Make a running mission idle (development only)",
        description=(
            "Owner only. Moves the mission's last activity back past the idle limit, so it"
            " stops running as if a day had passed. 404 when test grants are switched off."
        ),
        request=None,
        responses={200: MissionSharingSerializer, **error_responses(401, 403, 404)},
    )
    def post(self, request, mission_id):
        with transaction.atomic():
            mission = lock_owned_mission_or_error(request.user, mission_id)
            dev.make_idle(mission)
        return _status(mission)


class DevSeatsView(DevOnlyView):
    @extend_schema(
        tags=["Missions"],
        summary="Fill a mission's seats with placeholder players (development only)",
        description=(
            "Owner only. Adds placeholder players, or removes them, until the mission has"
            " `players` active members. Real members are never removed. 404 when test grants"
            " are switched off."
        ),
        request=DevFillSeatsSerializer,
        responses={200: MissionSharingSerializer, **error_responses(400, 401, 403, 404)},
    )
    def post(self, request, mission_id):
        params = DevFillSeatsSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        with transaction.atomic():
            mission = lock_owned_mission_or_error(request.user, mission_id)
            dev.fill_seats(mission, params.validated_data["players"])
        return _status(mission)

    @extend_schema(
        tags=["Missions"],
        summary="Remove a mission's placeholder players (development only)",
        description="Owner only. 204 whether or not there were any.",
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def delete(self, request, mission_id):
        with transaction.atomic():
            mission = lock_owned_mission_or_error(request.user, mission_id)
            dev.remove_placeholders(mission)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DevSweepView(DevOnlyView):
    @extend_schema(
        tags=["Missions"],
        summary="Take my uncovered missions off the server now (development only)",
        description=(
            "Runs the daily sweep of missions nobody pays for on the signed-in user's own"
            " missions with no grace: each one their cover doesn't pay for comes off the server"
            " now (`reason: not_covered`), and covered ones lose their `uncovered_since`. 404"
            " when test grants are switched off."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def post(self, request):
        grace = request.query_params.get("grace_days", "0")
        if not (grace.isascii() and grace.isdecimal() and int(grace) <= 3650):
            return Response({"grace_days": ["A whole number of days, 0 to 3650."]}, status=400)
        sweep_uncovered(user=request.user, grace_days=int(grace))
        return Response(status=status.HTTP_204_NO_CONTENT)
