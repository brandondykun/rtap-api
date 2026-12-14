from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.views.auth import ThrottledView
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions import events
from missions.access import (
    can_invite,
    lock_live_mission_or_404,
    visible_mission_or_404,
)
from missions.membership import join_mission
from missions.models import Mission, MissionJoinRequest, MissionMember, normalize_join_code
from missions.permissions import CanShare, require_callsign
from missions.serializers import (
    InviteAcceptedSerializer,
    JoinRequestCreateSerializer,
    JoinRequestSerializer,
    MissionJoinRequestSerializer,
    WaitingRequestsSerializer,
)
from subscriptions.entitlements import require_can_join

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]
PENDING = MissionJoinRequest.State.PENDING
DECLINED = MissionJoinRequest.State.DECLINED


def _not_found() -> ApiError:
    return ApiError("not_found", "Not found.", 404)


def _require_can_invite(user, mission) -> None:
    if not can_invite(user, mission):
        raise ApiError(
            "not_allowed_to_invite", "Only the owner can invite to this mission right now.", 403
        )


def _my_requests():
    return MissionJoinRequest.objects.select_related("mission")


def _lock_pending_request(mission_id, request_id) -> tuple[Mission, MissionJoinRequest]:
    """Lock the mission, then read a pending request of it under the lock; anything else (gone,
    already answered, another mission's) is a 404."""
    mission = lock_live_mission_or_404(mission_id)
    join_request = (
        MissionJoinRequest.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(pk=request_id, mission=mission, state=PENDING)
        .first()
    )
    if join_request is None:
        raise _not_found()
    return mission, join_request


class MyJoinRequestsView(ThrottledView):
    """Throttled on POST only (scope `mission_join_request`)."""

    @property
    def throttle_scope(self):
        return "mission_join_request" if self.request.method == "POST" else None

    def get_permissions(self):
        classes = [*BASE_PERMISSIONS]
        if self.request.method == "POST":
            classes.append(CanShare)
        return [cls() for cls in classes]

    @extend_schema(
        tags=["Join requests"],
        summary="My join requests",
        description=(
            "Requests the signed-in user has sent, waiting for approval or declined, oldest"
            " first, for missions that still exist. Doesn't need a subscription."
        ),
        responses={200: JoinRequestSerializer(many=True), **error_responses(401, 403)},
    )
    def get(self, request):
        requests = (
            _my_requests()
            .filter(user=request.user, mission__deleted_at__isnull=True)
            .order_by("created_at")
        )
        return Response(JoinRequestSerializer(requests, many=True).data)

    @extend_schema(
        tags=["Join requests"],
        summary="Request to join a mission",
        description=(
            "Send a mission's join code, scanned from its QR or typed (8 characters; any case,"
            " dashes and spaces ignored). An owner or a member (when the mission lets"
            " members invite) can then approve or decline. An unknown or reset code is 404"
            " `join_code_invalid`; an active member gets `already_member`, a pending request"
            " `already_requested`. Pending requests don't hold seats: seats are checked on"
            " approval. A declined request goes back to pending."
            " Needs a callsign (`callsign_required`) and sharing to be on (`sharing_disabled`);"
            " rate limited."
        ),
        request=JoinRequestCreateSerializer,
        responses={201: JoinRequestSerializer, **error_responses(400, 401, 403, 404, 429)},
    )
    def post(self, request):
        serializer = JoinRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        require_callsign(request.user)
        code = normalize_join_code(serializer.validated_data["code"])
        with transaction.atomic():
            mission_id = (
                Mission.objects.filter(join_code=code, deleted_at__isnull=True)
                .values_list("pk", flat=True)
                .first()
                if code
                else None
            )
            if mission_id is None:
                raise ApiError("join_code_invalid", "That code isn't valid any more.", 404)
            try:
                mission = lock_live_mission_or_404(mission_id)
            except ApiError:
                raise ApiError(
                    "join_code_invalid", "That code isn't valid any more.", 404
                ) from None
            if mission.join_code != code:  # reset while this request waited for the lock
                raise ApiError("join_code_invalid", "That code isn't valid any more.", 404)
            if mission.members.filter(user=request.user, state=MissionMember.State.ACTIVE).exists():
                raise ApiError("already_member", "You are already a member.", 400)
            existing = mission.join_requests.filter(user=request.user).first()
            if existing is not None and existing.state == PENDING:
                raise ApiError("already_requested", "You already asked to join.", 400)
            if existing is None:
                join_request = MissionJoinRequest.objects.create(mission=mission, user=request.user)
            else:
                join_request = existing
                join_request.state = PENDING
                join_request.answered_by = None
                join_request.answered_at = None
                join_request.save(update_fields=["state", "answered_by", "answered_at"])
            events.record_join_request(mission, request.user, join_request, events.SENT)
        join_request = _my_requests().get(pk=join_request.pk)
        return Response(JoinRequestSerializer(join_request).data, status=201)


class MyJoinRequestDetailView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Join requests"],
        summary="Cancel or dismiss a join request",
        description=(
            "Withdraw a request that is waiting for approval, or dismiss one that was declined."
        ),
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def delete(self, request, request_id):
        with transaction.atomic():
            mission_id = (
                MissionJoinRequest.objects.filter(pk=request_id, user=request.user)
                .values_list("mission_id", flat=True)
                .first()
            )
            if mission_id is None:
                raise _not_found()
            mission = Mission.objects.select_for_update().filter(pk=mission_id).first()
            join_request = (
                MissionJoinRequest.objects.select_for_update(of=("self",))
                .select_related("user")
                .filter(pk=request_id, user=request.user)
                .first()
            )
            if mission is None or join_request is None:
                raise _not_found()
            if join_request.state == PENDING:
                events.record_join_request(mission, request.user, join_request, events.CANCELLED)
            join_request.delete()
        return Response(status=204)


class WaitingRequestsView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Join requests"],
        summary="Requests waiting on my missions",
        description=(
            "For each mission the signed-in user can approve requests on (they own it, or are an"
            " active member while it lets members invite), how many join requests wait: missions"
            " with none aren't listed. For the app's indicators; the requests themselves come from"
            " the mission's own list."
        ),
        responses={200: WaitingRequestsSerializer(many=True), **error_responses(401, 403)},
    )
    def get(self, request):
        user = request.user
        member_of = MissionMember.objects.filter(
            user=user, state=MissionMember.State.ACTIVE
        ).values("mission_id")
        rows = (
            Mission.objects.filter(deleted_at__isnull=True)
            .filter(Q(owner=user) | Q(members_can_invite=True, pk__in=member_of))
            .annotate(count=Count("join_requests", filter=Q(join_requests__state=PENDING)))
            .filter(count__gt=0)
            .order_by("pk")
            .values("pk", "count")
        )
        data = [{"mission_id": row["pk"], "count": row["count"]} for row in rows]
        return Response(WaitingRequestsSerializer(data, many=True).data)


class MissionJoinRequestsView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Join requests"],
        summary="A mission's pending join requests",
        description=(
            "People waiting to be let in, oldest first. The owner can see them, and so can any"
            " active member when the mission lets members invite (`not_allowed_to_invite`"
            " otherwise). A mission the user isn't in is 404."
        ),
        responses={
            200: MissionJoinRequestSerializer(many=True),
            **error_responses(401, 403, 404),
        },
    )
    def get(self, request, mission_id):
        mission = visible_mission_or_404(request.user, mission_id)
        _require_can_invite(request.user, mission)
        requests = (
            MissionJoinRequest.objects.select_related("user")
            .filter(mission=mission, state=PENDING)
            .order_by("created_at")
        )
        return Response(MissionJoinRequestSerializer(requests, many=True).data)


class JoinRequestApproveView(APIView):
    permission_classes = [*BASE_PERMISSIONS, CanShare]

    @extend_schema(
        tags=["Join requests"],
        summary="Approve a join request",
        description=(
            "Let the person in: they become an active member (the mission reaches their device"
            " through sync) and any invite to them is dropped. The owner can approve, and so can"
            " any active member when the mission lets members invite (`not_allowed_to_invite`"
            " otherwise). The approver needs a callsign (`callsign_required`). A request that was"
            " withdrawn or already answered is 404. The mission must be running (409"
            " `mission_not_running`) and have a free seat (409 `mission_full`, with `players` and"
            " `seats`); the request stays pending."
        ),
        request=None,
        responses={200: InviteAcceptedSerializer, **error_responses(401, 403, 404, 409)},
    )
    def post(self, request, mission_id, request_id):
        with transaction.atomic():
            _require_can_invite(request.user, visible_mission_or_404(request.user, mission_id))
            require_callsign(request.user)
            mission, join_request = _lock_pending_request(mission_id, request_id)
            _require_can_invite(request.user, mission)
            require_can_join(mission)
            events.record_join_request(mission, request.user, join_request, events.ACCEPTED)
            requester = join_request.user
            join_request.delete()
            join_mission(mission, requester, actor=request.user)
        return Response(InviteAcceptedSerializer({"mission_id": mission.pk}).data)


class JoinRequestDeclineView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Join requests"],
        summary="Decline a join request",
        description=(
            "Turn the request down. The person sees it as declined and can dismiss it or ask"
            " again. Same permissions as approving, except it doesn't need a subscription."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def post(self, request, mission_id, request_id):
        with transaction.atomic():
            _require_can_invite(request.user, visible_mission_or_404(request.user, mission_id))
            mission, join_request = _lock_pending_request(mission_id, request_id)
            _require_can_invite(request.user, mission)
            join_request.state = DECLINED
            join_request.answered_by = request.user
            join_request.answered_at = timezone.now()
            join_request.save(update_fields=["state", "answered_by", "answered_at"])
            events.record_join_request(mission, request.user, join_request, events.DECLINED)
        return Response(status=204)
