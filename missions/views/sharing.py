from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions import sharing
from missions.access import lock_owned_mission_or_error, visible_mission_or_404
from missions.lifecycle import take_off_server
from missions.models import MissionMember
from missions.serializers import (
    MissionAddPassSerializer,
    MissionSharingSerializer,
    MissionStartSerializer,
)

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
            "Every active member must fit the host's seats. `op_pass` starts it with that unused"
            " Op Pass of the host's: it is bound to this mission for good and its clock starts."
            " A pass is only used when named here; without one, only the subscription (or a"
            " pass already on this mission) counts.\n\n"
            "- **409 `other_mission_running`:** `data` has the running mission's `mission_id`"
            " and `name`.\n"
            "- **409 `op_pass_unavailable`:** the pass picked is used, refunded or not theirs.\n"
            "- **409 `op_pass_needed`:** only an unused pass of theirs would cover it: pick one.\n"
            "- **403 `no_entitlement`:** no subscription or Op Pass covers the mission.\n"
            "- **403 `over_seat_cap`:** `data` has `players` and `seats`."
        ),
        request=MissionStartSerializer,
        responses={200: MissionSharingSerializer, **error_responses(400, 401, 403, 404, 409)},
    )
    def post(self, request, mission_id):
        serializer = MissionStartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        op_pass = serializer.validated_data.get("op_pass")
        return _status(sharing.start_mission(request.user, mission_id, op_pass_id=op_pass))


class MissionAddPassView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Use an Op Pass on a running mission",
        description=(
            "Owner only (`not_mission_owner`). Binds one of the host's unused Op Passes to the"
            " running mission for more seats; its clock starts now.\n\n"
            "- **409 `mission_not_running`:** start it with the pass instead.\n"
            "- **409 `op_pass_unavailable`:** the pass is used, refunded or not theirs.\n"
            "- **409 `op_pass_too_small`:** it adds no seats; `data` has `pass_seats` and"
            " `seats`."
        ),
        request=MissionAddPassSerializer,
        responses={200: MissionSharingSerializer, **error_responses(400, 401, 403, 404, 409)},
    )
    def post(self, request, mission_id):
        serializer = MissionAddPassSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mission = sharing.add_op_pass(
            request.user, mission_id, serializer.validated_data["op_pass"]
        )
        return _status(mission)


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


class MissionStopLocationsView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Stop everyone's location sharing in a mission",
        description=(
            "Owner only (`not_mission_owner`). Running or not: sets `location_stopped_at` (it"
            " syncs with the mission), clears every member's live position and sends each open"
            " live socket `location_stopped` (it stays connected). From then on a phone's"
            " positions are refused with 409 `location_stopped` (the socket: a `location_stopped`"
            " message) until it sends `location_stopped_at` back as `ack_stop`, which the app"
            " does once its person turns sharing on again."
        ),
        request=None,
        responses={200: MissionSharingSerializer, **error_responses(401, 403, 404)},
    )
    def post(self, request, mission_id):
        return _status(sharing.stop_locations(request.user, mission_id))


class MissionKeepOnDeviceView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Missions"],
        summary="Keep a mission on this device only",
        description=(
            "Owner only (`not_mission_owner`). Takes a mission that was only ever synced (never"
            " shared) off the server at once, with no grace: every device of the account gets"
            " the owner's row as departing (`reason: kept_on_device`), copies the mission"
            " locally and keeps it. Acknowledging that departure does not stop the sync, so the"
            " account's other devices that come online in the next 30 days copy it too; then"
            " it is removed from the server.\n\n"
            "- **409 `mission_shared`:** the mission has been shared (or started), so it stays in"
            " the cloud."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404, 409)},
    )
    def post(self, request, mission_id):
        with transaction.atomic():
            mission = lock_owned_mission_or_error(request.user, mission_id)
            if not mission.sync_only or mission.started_at is not None:
                raise ApiError(
                    "mission_shared",
                    "This mission has been shared, so it stays in the cloud.",
                    409,
                )
            take_off_server(mission, MissionMember.Reason.KEPT_ON_DEVICE)
        return Response(status=204)
