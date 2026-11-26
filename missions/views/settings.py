from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.access import is_owner, lock_live_mission_or_404, visible_mission_or_404
from missions.models import Mission, new_join_code
from missions.serializers import JoinCodeSerializer, MissionSettingsSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


def _owner_mission_or_error(user, mission_id) -> Mission:
    """Lock the mission for an owner-only change: 404 when the user can't see it, 403
    `not_mission_owner` when they can but don't own it."""
    visible_mission_or_404(user, mission_id)
    mission = lock_live_mission_or_404(mission_id)
    if not is_owner(user, mission):
        raise ApiError("not_mission_owner", "Only the mission owner can do that.", 403)
    return mission


class MissionSettingsView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Change a mission's settings",
        description=(
            'Turn "members can invite" on or off. Owner only (`not_mission_owner`). Turning it'
            " off leaves pending invites and requests valid; members just can't send or answer"
            " new ones. The change reaches devices through sync."
        ),
        request=MissionSettingsSerializer,
        responses={200: MissionSettingsSerializer, **error_responses(400, 401, 403, 404)},
    )
    def patch(self, request, mission_id):
        serializer = MissionSettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            mission = _owner_mission_or_error(request.user, mission_id)
            mission.members_can_invite = serializer.validated_data["members_can_invite"]
            mission.save(update_fields=["members_can_invite"])
        return Response(MissionSettingsSerializer(mission).data)


class JoinCodeView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="A mission's join code",
        description=(
            "The code shown as the mission's QR. Any active member can see it; every request to"
            " join still needs a member's approval."
        ),
        responses={200: JoinCodeSerializer, **error_responses(401, 403, 404)},
    )
    def get(self, request, mission_id):
        mission = visible_mission_or_404(request.user, mission_id)
        return Response(JoinCodeSerializer({"code": mission.join_code}).data)


class JoinCodeResetView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Reset a mission's join code",
        description=(
            "Make a new code; the old one stops working. Owner only (`not_mission_owner`)."
            " Pending requests stay."
        ),
        request=None,
        responses={200: JoinCodeSerializer, **error_responses(401, 403, 404)},
    )
    def post(self, request, mission_id):
        with transaction.atomic():
            mission = _owner_mission_or_error(request.user, mission_id)
            mission.join_code = new_join_code()
            mission.save(update_fields=["join_code"])
        return Response(JoinCodeSerializer({"code": mission.join_code}).data)
