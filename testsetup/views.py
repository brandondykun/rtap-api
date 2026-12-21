"""Staging-only test-setup endpoints (404 unless TEST_SETUP_ENABLED and the caller is listed).

Design: docs/superpowers/specs/2026-12-17-staging-test-setup-design.md"""

import time

from django.conf import settings
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from live.store import LiveUnavailable, get_store
from missions.models import Mission, MissionMember
from missions.serializers import MissionSharingSerializer
from missions.sharing import host_cover_changed, sharing_status
from subscriptions import entitlements

from .serializers import (
    CreateMissionSerializer,
    EmailCodeSerializer,
    FreshAccountSerializer,
    LimitsSerializer,
    PublishLegalSerializer,
    QuietRequestSerializer,
)
from .services import (
    agreements_to_current,
    create_mission,
    end_passes_in_use,
    fresh_account,
    publish_next,
    purge_account,
    quiet_join_request,
    reset_user,
    set_max_hosted_missions,
    swap_code,
)


class TestSetupView(APIView):
    """Base for every test-setup endpoint: off or not listed means it does not exist."""

    __test__ = False  # not a test class, whatever its name
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        # Before authentication, so off answers 404 even to a bad or stale token.
        if not settings.TEST_SETUP_ENABLED:
            raise Http404
        super().initial(request, *args, **kwargs)

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.user.email.lower() not in settings.TEST_SETUP_ACCOUNTS:
            raise Http404


def target_email(caller, email: str) -> str:
    """The throwaway account a call names (in TEST_SETUP_THROWAWAY), not the caller's; else 404."""
    email = email.strip().lower()
    if email not in settings.TEST_SETUP_THROWAWAY or email == caller.email.lower():
        raise Http404
    return email


@extend_schema(exclude=True)
class MissionsView(TestSetupView):
    def get(self, request):
        """The caller's own missions on the server (not deleted), by name, with whether each runs:
        what a flow checks to see which of the device's missions reached the server."""
        missions = Mission.objects.filter(owner=request.user, deleted_at__isnull=True)
        body = [
            {"id": str(m.pk), "name": m.name, "running": entitlements.is_running(m)}
            for m in missions.order_by("name")
        ]
        return Response(body)

    def post(self, request):
        params = CreateMissionSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        mission = create_mission(
            request.user, params.validated_data["name"], start=params.validated_data["start"]
        )
        body = {
            "id": str(mission.pk),
            "join_code": mission.join_code,
            "sharing": MissionSharingSerializer(sharing_status(mission)).data,
        }
        return Response(body, status=status.HTTP_201_CREATED)


@extend_schema(exclude=True)
class ResetView(TestSetupView):
    def post(self, request):
        reset_user(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(exclude=True)
class LegalView(TestSetupView):
    def post(self, request):
        params = PublishLegalSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        versions = publish_next(params.validated_data["kinds"])
        body = {kind: version.isoformat() for kind, version in versions.items()}
        return Response(body, status=status.HTTP_201_CREATED)


@extend_schema(exclude=True)
class AccountsView(TestSetupView):
    """A throwaway test account: made fresh (POST) or purged (DELETE ?email=)."""

    def post(self, request):
        params = FreshAccountSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        email = target_email(request.user, params.validated_data["email"])
        user = fresh_account(
            email,
            params.validated_data["password"],
            confirmed=params.validated_data["confirmed"],
            callsign=params.validated_data["callsign"],
            agreed=params.validated_data["agreed"],
        )
        return Response({"public_id": user.public_id}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        email = request.query_params.get("email")
        if not email:
            return Response({"email": ["This field is required."]}, status=400)
        purge_account(target_email(request.user, email))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(exclude=True)
class EmailCodeView(TestSetupView):
    """Stands in for reading a test account's inbox: the code the app just asked for, swapped
    for one this answers with."""

    def post(self, request):
        params = EmailCodeSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        email = target_email(request.user, params.validated_data["email"])
        user = User.objects.filter(email=email).first()
        code = swap_code(user, params.validated_data["purpose"]) if user else None
        if code is None:
            raise Http404
        return Response({"code": code})


@extend_schema(exclude=True)
class PositionsView(TestSetupView):
    """Who the live store shows on a mission right now (the rule the live connection uses),
    for a caller who is an active member: what a flow checks to see a position went."""

    def get(self, request, mission_id):
        if not MissionMember.objects.filter(
            mission_id=mission_id, user=request.user, state=MissionMember.State.ACTIVE
        ).exists():
            raise Http404
        try:
            shown = get_store().snapshot(str(mission_id), int(time.time() * 1000))
        except LiveUnavailable:
            return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
        body = [
            {"public_id": s.public_id, "source": s.position.source, "at": s.position.at}
            for s in sorted(shown, key=lambda s: s.public_id)
        ]
        return Response(body)


@extend_schema(exclude=True)
class PassesEndView(TestSetupView):
    """The caller's test Op Passes in use run out now, as if their hours were up."""

    def post(self, request):
        seconds = request.data.get("seconds", 0) if isinstance(request.data, dict) else 0
        if isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= 3600:
            return Response({"seconds": ["0 to 3600."]}, status=status.HTTP_400_BAD_REQUEST)
        end_passes_in_use(request.user, seconds)
        host_cover_changed(request.user.pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(exclude=True)
class LimitsView(TestSetupView):
    """The site-wide hosted-missions limit; reset/ puts it back."""

    def patch(self, request):
        params = LimitsSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        set_max_hosted_missions(params.validated_data["max_hosted_missions"])
        return Response(params.validated_data)


@extend_schema(exclude=True)
class AgreementsView(TestSetupView):
    """How many times the caller (or, with ?email=, a throwaway account) agreed to the current
    Terms version."""

    def get(self, request):
        email = request.query_params.get("email")
        user = request.user
        if email:
            user = User.objects.filter(email=target_email(request.user, email)).first()
            if user is None:
                raise Http404
        return Response({"count": agreements_to_current(user)})


@extend_schema(exclude=True)
class QuietRequestView(TestSetupView):
    """The caller asks to join `mission_id` without moving anyone's inbox stamp: only a fetch of
    the lists (pull to refresh on Team) shows it."""

    def post(self, request):
        params = QuietRequestSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        try:
            made = quiet_join_request(request.user, params.validated_data["mission_id"])
        except ValueError as e:
            return Response({"code": str(e)}, status=status.HTTP_409_CONFLICT)
        if made is None:
            raise Http404
        return Response({"id": str(made.pk)}, status=status.HTTP_201_CREATED)
