from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.identity import normalize_public_id
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.access import is_owner, visible_mission_or_404
from missions.lifecycle import remove_member
from missions.models import Mission, MissionMember
from missions.serializers import MemberSerializer, RemoveMemberSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


def _not_found() -> ApiError:
    return ApiError("not_found", "Not found.", 404)


def _owner_cannot_leave() -> ApiError:
    return ApiError("owner_cannot_leave", "The owner can't leave; delete the mission instead.", 400)


class MissionMembersView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        responses={200: MemberSerializer(many=True), **error_responses(401, 403, 404)},
    )
    def get(self, request, mission_id):
        mission = visible_mission_or_404(request.user, mission_id)
        rows = (
            mission.members.filter(state=MissionMember.State.ACTIVE)
            .select_related("user")
            .order_by("joined_at", "pk")
        )
        data = [
            {
                "public_id": row.user.public_id,
                "preferred_callsign": row.user.preferred_callsign,
                "joined_at": row.joined_at,
                "is_owner": is_owner(row.user, mission),
            }
            for row in rows
        ]
        data.sort(key=lambda item: not item["is_owner"])  # stable: owner first
        return Response(MemberSerializer(data, many=True).data)


class MissionLeaveView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        request=None,
        responses={204: None, **error_responses(400, 401, 403, 404)},
    )
    def post(self, request, mission_id):
        with transaction.atomic():
            Mission.objects.select_for_update().filter(pk=mission_id).first()
            mission = visible_mission_or_404(request.user, mission_id)
            if is_owner(request.user, mission):
                raise _owner_cannot_leave()
            MissionMember.objects.filter(
                mission=mission, user=request.user, state=MissionMember.State.ACTIVE
            ).delete()
        return Response(status=204)


class MissionMemberRemoveView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        request=RemoveMemberSerializer,
        responses={204: None, **error_responses(400, 401, 403, 404)},
    )
    def post(self, request, mission_id, public_id):
        serializer = RemoveMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            Mission.objects.select_for_update().filter(pk=mission_id).first()
            mission = visible_mission_or_404(request.user, mission_id)
            if not is_owner(request.user, mission):
                raise ApiError("not_mission_owner", "Only the mission owner can remove.", 403)
            pid = normalize_public_id(public_id)
            if pid and pid == request.user.public_id:
                raise _owner_cannot_leave()
            member = (
                MissionMember.objects.filter(
                    mission=mission, user__public_id=pid, state=MissionMember.State.ACTIVE
                ).first()
                if pid
                else None
            )
            if member is None:
                raise _not_found()
            remove_member(mission, member, force=serializer.validated_data["force"])
        return Response(status=204)
