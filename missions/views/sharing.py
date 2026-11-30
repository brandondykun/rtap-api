from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions import sharing
from missions.access import visible_mission_or_404
from missions.serializers import MissionSharingSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


def _status(mission) -> Response:
    return Response(MissionSharingSerializer(sharing.sharing_status(mission)).data)


class MissionSharingView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Whether a mission is running",
        description="Any active member: the mission's sharing state, players and seats.",
        responses={200: MissionSharingSerializer, **error_responses(401, 403, 404)},
    )
    def get(self, request, mission_id):
        return _status(visible_mission_or_404(request.user, mission_id))


class MissionStartView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Start sharing a mission",
        description=(
            "Owner only (`not_mission_owner`). Starts the mission, or starts it again where it"
            " left off; already running changes nothing. A host runs one mission at a time.\n\n"
            "Every active member must fit the host's seats. When the subscription doesn't cover"
            " them, the host's smallest unused Op Pass that does is used: it is bound to this"
            " mission for good and its clock starts.\n\n"
            "- **409 `other_mission_running`:** `data` has the running mission's `mission_id`"
            " and `name`.\n"
            "- **403 `no_entitlement`:** no subscription or Op Pass covers the mission.\n"
            "- **403 `over_seat_cap`:** `data` has `players` and `seats`."
        ),
        request=None,
        responses={200: MissionSharingSerializer, **error_responses(401, 403, 404, 409)},
    )
    def post(self, request, mission_id):
        return _status(sharing.start_mission(request.user, mission_id))


class MissionEndView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="End sharing a mission",
        description=(
            "Owner only (`not_mission_owner`). Stops sharing; the map, members and history stay"
            " and starting it again picks up where it left off. Not running changes nothing."
        ),
        request=None,
        responses={200: MissionSharingSerializer, **error_responses(401, 403, 404)},
    )
    def post(self, request, mission_id):
        return _status(sharing.end_mission(request.user, mission_id))
