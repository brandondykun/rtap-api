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
from missions.lifecycle import leave_mission, remove_member
from missions.models import Mission, MissionMember
from missions.serializers import LeaveSerializer, MemberSerializer, RemoveMemberSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


def _not_found() -> ApiError:
    return ApiError("not_found", "Not found.", 404)


def _owner_cannot_leave() -> ApiError:
    return ApiError("owner_cannot_leave", "The owner can't leave; delete the mission instead.", 400)


class MissionMembersView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Members"],
        summary="List members",
        description=(
            "The mission's active members, owner first, then by join time. Any active member can"
            " see them. A mission the user isn't in is 404."
        ),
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
                "preferred_callsign": row.callsign,  # shown in this mission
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
        tags=["Members"],
        summary="Leave a mission",
        description=(
            "Leave the mission. Membership ends at once, so the app must copy the mission locally"
            " before calling this; after it, sync stops sending the mission. The owner can't"
            " leave (`owner_cannot_leave`); they delete the mission instead. Send the phone's"
            " departure `token` (a new UUID) and whether the user chose to `keep_copy`; the"
            " account's other phones learn both from `GET departures/` and `mission_departing`."
        ),
        request=LeaveSerializer,
        responses={204: None, **error_responses(400, 401, 403, 404)},
    )
    def post(self, request, mission_id):
        serializer = LeaveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            Mission.objects.select_for_update().filter(pk=mission_id).first()
            mission = visible_mission_or_404(request.user, mission_id)
            if is_owner(request.user, mission):
                raise _owner_cannot_leave()
            leave_mission(mission, request.user, **serializer.validated_data)
        return Response(status=204)


class MissionMemberRemoveView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Members"],
        summary="Remove a member",
        description=(
            "Owner only (`not_mission_owner` otherwise). With `force: false` (the default) the"
            " member keeps a local copy: the mission shows up in their Departures until their"
            " device copies it. With `force: true` the mission is deleted from their device."
            " Removing the owner is refused (`owner_cannot_leave`); a public ID that isn't an"
            " active member is 404."
        ),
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
            remove_member(
                mission, member, force=serializer.validated_data["force"], actor=request.user
            )
        return Response(status=204)
