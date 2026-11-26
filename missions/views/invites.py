from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.identity import normalize_public_id
from accounts.models import User
from accounts.views.auth import ThrottledView
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from core.site_settings import get_site_settings
from missions import events
from missions.access import can_invite, is_owner, seats_used, visible_mission_or_404
from missions.models import Mission, MissionInvite, MissionMember
from missions.permissions import CanShare, require_callsign
from missions.serializers import (
    InviteAcceptedSerializer,
    InviteCreateSerializer,
    InviteSerializer,
)

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


def _not_found() -> ApiError:
    return ApiError("not_found", "Not found.", 404)


def _invite_queryset():
    return MissionInvite.objects.select_related("mission", "invited_user", "invited_by")


def _my_invite_or_404(user, invite_id) -> MissionInvite:
    invite = _invite_queryset().filter(pk=invite_id, invited_user=user).first()
    if invite is None:
        raise _not_found()
    return invite


def _lock_my_invite_and_mission(user, invite_id) -> tuple[MissionInvite, Mission]:
    """Lock the invite's mission, then re-read the invite under the lock: a cancel (or another
    accept or decline) that committed while this request waited has removed it -> 404. Every
    invite change locks the mission first, so they run one at a time."""
    invite = _my_invite_or_404(user, invite_id)
    mission = _lock_live_mission(invite.mission_id)
    invite = _invite_queryset().select_for_update(of=("self",)).filter(pk=invite.pk).first()
    if invite is None:
        raise _not_found()
    return invite, mission


def _require_can_invite(user, mission) -> None:
    if not can_invite(user, mission):
        raise ApiError(
            "not_allowed_to_invite", "Only the owner can invite to this mission right now.", 403
        )


def _lock_live_mission(mission_id) -> Mission:
    """Lock the mission row; a deleted or missing mission is a 404."""
    mission = (
        Mission.objects.select_for_update().filter(pk=mission_id, deleted_at__isnull=True).first()
    )
    if mission is None:
        raise _not_found()
    return mission


class MissionInvitesView(ThrottledView):
    """Throttled on POST only (scope `mission_invite`)."""

    @property
    def throttle_scope(self):
        return "mission_invite" if self.request.method == "POST" else None

    def get_permissions(self):
        classes = [*BASE_PERMISSIONS]
        if self.request.method == "POST":
            classes.append(CanShare)
        return [cls() for cls in classes]

    @extend_schema(
        tags=["Invites"],
        summary="List a mission's pending invites",
        description=(
            "Invites to this mission that haven't been answered yet, oldest first. The owner can"
            " see them, and so can any active member when the mission lets members invite"
            " (`not_allowed_to_invite` otherwise). A mission the user isn't in is 404."
        ),
        responses={200: InviteSerializer(many=True), **error_responses(401, 403, 404)},
    )
    def get(self, request, mission_id):
        mission = visible_mission_or_404(request.user, mission_id)
        _require_can_invite(request.user, mission)
        invites = _invite_queryset().filter(mission=mission).order_by("created_at")
        return Response(InviteSerializer(invites, many=True).data)

    @extend_schema(
        tags=["Invites"],
        summary="Invite a user",
        description=(
            "Invite a user to this mission by their public ID. The owner can invite, and so can any"
            " active member when the mission lets members invite (`not_allowed_to_invite`"
            " otherwise). The caller needs a callsign (`callsign_required`)."
            " Refused when the user doesn't exist (`user_not_found`), is the caller, is already a"
            " member or already invited, or when the mission has no free seats (`mission_full`;"
            " members plus pending invites count against the site's seat cap). Needs sharing to"
            " be on (`sharing_disabled`); rate limited."
        ),
        request=InviteCreateSerializer,
        responses={201: InviteSerializer, **error_responses(400, 401, 403, 404, 429)},
    )
    def post(self, request, mission_id):
        serializer = InviteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            _require_can_invite(request.user, visible_mission_or_404(request.user, mission_id))
            require_callsign(request.user)
            mission = _lock_live_mission(mission_id)
            _require_can_invite(request.user, mission)
            pid = normalize_public_id(serializer.validated_data["public_id"])
            invitee = (
                User.objects.filter(
                    public_id=pid, is_active=True, deletion_due_at__isnull=True
                ).first()
                if pid
                else None
            )
            if invitee is None:
                raise ApiError("user_not_found", "No user with that ID.", 404)
            if invitee.pk == request.user.pk:
                raise ApiError("cannot_invite_self", "You can't invite yourself.", 400)
            if mission.members.filter(user=invitee, state=MissionMember.State.ACTIVE).exists():
                raise ApiError("already_member", "That user is already a member.", 400)
            if mission.invites.filter(invited_user=invitee).exists():
                raise ApiError("already_invited", "That user already has an invite.", 400)
            if seats_used(mission) >= get_site_settings().max_mission_seats:
                raise ApiError("mission_full", "This mission has no free seats.", 400)
            created = MissionInvite.objects.create(
                mission=mission, invited_user=invitee, invited_by=request.user
            )
            events.record_invite(mission, request.user, created, events.SENT)
        created = _invite_queryset().get(pk=created.pk)
        return Response(InviteSerializer(created).data, status=201)


class MissionInviteDetailView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Invites"],
        summary="Cancel an invite",
        description=(
            "Withdraw a pending invite before it is answered. Only the member who sent it or the"
            " mission's owner can cancel (`not_mission_owner` otherwise)."
        ),
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def delete(self, request, mission_id, invite_id):
        with transaction.atomic():
            visible_mission_or_404(request.user, mission_id)
            mission = _lock_live_mission(mission_id)  # invite changes lock the mission first
            invite = (
                MissionInvite.objects.select_for_update(of=("self",))
                .select_related("invited_user")
                .filter(pk=invite_id, mission=mission)
                .first()
            )
            if invite is None:
                raise _not_found()
            if invite.invited_by_id != request.user.pk and not is_owner(request.user, mission):
                raise ApiError(
                    "not_mission_owner", "Only the sender or the mission owner can cancel.", 403
                )
            events.record_invite(mission, request.user, invite, events.CANCELLED)
            invite.delete()
        return Response(status=204)


class MyInvitesView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Invites"],
        summary="My invites",
        description=(
            "Invites waiting for the signed-in user to accept or decline, oldest first, with the"
            " mission's name and who sent each one. Doesn't need a subscription, so someone"
            " without one still sees the invite."
        ),
        responses={200: InviteSerializer(many=True), **error_responses(401, 403)},
    )
    def get(self, request):
        invites = (
            _invite_queryset()
            .filter(invited_user=request.user, mission__deleted_at__isnull=True)
            .order_by("created_at")
        )
        return Response(InviteSerializer(invites, many=True).data)


class InviteAcceptView(APIView):
    permission_classes = [*BASE_PERMISSIONS, CanShare]

    @extend_schema(
        tags=["Invites"],
        summary="Accept an invite",
        description=(
            "Join the mission. Returns its id; the mission then reaches the device through sync."
            " A cancelled invite, or a mission deleted in the meantime, is 404. Needs sharing to"
            " be on (`sharing_disabled`). The user needs a callsign (`callsign_required`)."
        ),
        request=None,
        responses={200: InviteAcceptedSerializer, **error_responses(401, 403, 404)},
    )
    def post(self, request, invite_id):
        require_callsign(request.user)
        with transaction.atomic():
            invite, mission = _lock_my_invite_and_mission(request.user, invite_id)
            membership, joined = MissionMember.objects.get_or_create(
                mission=mission, user=request.user
            )
            if not joined and membership.state != MissionMember.State.ACTIVE:
                membership.state = MissionMember.State.ACTIVE
                membership.departure_reason = ""
                membership.departed_at = None
                membership.save(update_fields=["state", "departure_reason", "departed_at"])
                joined = True
            events.record_invite(mission, request.user, invite, events.ACCEPTED)
            if joined:
                events.record_member(mission, request.user, request.user, events.JOINED)
            invite.delete()
        return Response(InviteAcceptedSerializer({"mission_id": mission.pk}).data)


class InviteDeclineView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Invites"],
        summary="Decline an invite",
        description=(
            "Turn the invite down. It is removed, and the user can be invited again later."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def post(self, request, invite_id):
        with transaction.atomic():
            invite, mission = _lock_my_invite_and_mission(request.user, invite_id)
            events.record_invite(mission, request.user, invite, events.DECLINED)
            invite.delete()
        return Response(status=204)
