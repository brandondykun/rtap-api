from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions import inbox
from missions.access import lock_owned_mission_or_error, visible_mission_or_404
from missions.models import MissionMember, new_join_code
from missions.serializers import JoinCodeSerializer, MissionSettingsSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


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
            mission = lock_owned_mission_or_error(request.user, mission_id)
            on = serializer.validated_data["members_can_invite"]
            changed = mission.members_can_invite != on
            mission.members_can_invite = on
            mission.save(update_fields=["members_can_invite"])
            if changed:
                # Who approves changed: every member's waiting-request counts may differ now.
                inbox.stamp(
                    MissionMember.objects.filter(
                        mission=mission, state=MissionMember.State.ACTIVE
                    ).values_list("user_id", flat=True)
                )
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
            mission = lock_owned_mission_or_error(request.user, mission_id)
            mission.join_code = new_join_code()
            mission.save(update_fields=["join_code"])
        return Response(JoinCodeSerializer({"code": mission.join_code}).data)
