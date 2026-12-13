from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions import events
from missions.identity import set_callsign, taken_callsigns
from missions.lifecycle import _lock
from missions.models import MissionMember
from missions.serializers import MissionIdentityRequestSerializer, MissionIdentitySerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


class MissionIdentityView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Members"],
        summary="Set my callsign, rank, role and leader mark for this mission",
        description=(
            "Any active member, subscribed or not. Send any of callsign, rank, role and leader;"
            " '' goes back to the account's (a role of '' is Unspecified). A callsign or rank"
            " equal to the account's is stored as '' (it follows the account)."
            " Setting a callsign clears its automatic note. A callsign another active member"
            " shows is `callsign_taken` (409). Not an active member is 404."
        ),
        request=MissionIdentityRequestSerializer,
        responses={200: MissionIdentitySerializer, **error_responses(400, 401, 403, 404, 409)},
    )
    def patch(self, request, mission_id):
        serializer = MissionIdentityRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        with transaction.atomic():
            mission = _lock(mission_id)
            member = (
                MissionMember.objects.filter(
                    mission=mission, user=user, state=MissionMember.State.ACTIVE
                )
                .select_related("user")
                .first()
                if mission is not None and mission.deleted_at is None
                else None
            )
            if member is None:
                raise ApiError("not_found", "Not found.", 404)
            before = member.callsign
            if "callsign" in data:
                value = data["callsign"]
                set_callsign(member, "" if value == user.preferred_callsign else value, "")
                shown = member.mission_callsign or user.preferred_callsign
                if shown and shown in taken_callsigns(mission, excluding_user=user):
                    raise ApiError(
                        "callsign_taken", "Someone in this mission already uses that callsign.", 409
                    )
            if "rank" in data:
                value = data["rank"]
                member.mission_rank = "" if value == user.rank else value
            if "role" in data:
                member.mission_role = data["role"]
            if "leader" in data:
                member.mission_leader = data["leader"]
            member.save()
            if member.callsign != before:
                events.record_callsign_changed(mission, user, before, member.callsign)
        return Response(MissionIdentitySerializer(member).data)
