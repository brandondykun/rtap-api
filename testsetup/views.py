"""Staging-only test-setup endpoints (404 unless TEST_SETUP_ENABLED and the caller is listed).

Design: docs/superpowers/specs/2026-12-17-staging-test-setup-design.md"""

from django.conf import settings
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from missions.models import Mission
from missions.serializers import MissionSharingSerializer
from missions.sharing import sharing_status
from subscriptions import entitlements

from .serializers import CreateMissionSerializer, PublishLegalSerializer
from .services import create_mission, publish_next, reset_user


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
