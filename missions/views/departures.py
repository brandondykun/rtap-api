from datetime import timedelta

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.lifecycle import ENDED_DAYS, acknowledge_departure
from missions.models import MissionDeparture, MissionMember
from missions.serializers import DepartureSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


class MyDeparturesView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Departures"],
        summary="My departures",
        description=(
            "Missions the signed-in user has lost access to but whose local copy their device"
            " hasn't made yet: they were removed (`reason: removed`) or the owner deleted the"
            " mission (`reason: mission_deleted`). The mission keeps syncing to the device until"
            " the departure is acknowledged, so the app should copy each one locally, then"
            " acknowledge it (`pending: true`). A mission taken off the server for its whole"
            " account (`reason: not_covered`, nobody paid for it; `kept_on_device`, its owner"
            " kept it on their device only) stays pending and keeps syncing for 30 days even"
            " after the acknowledgement, so every device copies it; the owner's own mission"
            " arrives this way too. Also lists memberships that ended in the last 30"
            " days and are already acknowledged or were left (`pending: false`): another phone"
            " of the same account may not have copied that mission yet, so copy it if it isn't"
            " on this phone."
        ),
        responses={200: DepartureSerializer(many=True), **error_responses(401, 403)},
    )
    def get(self, request):
        rows = (
            MissionMember.objects.filter(user=request.user, state=MissionMember.State.DEPARTING)
            .select_related("mission")
            .order_by("departed_at", "pk")
        )
        data = [
            {
                "mission_id": row.mission_id,
                "token": row.departure_token,
                "keep_copy": True,
                "mission_name": row.mission.name,
                "reason": row.departure_reason,
                "departed_at": row.departed_at,
                "pending": True,
            }
            for row in rows
        ]
        ended = (
            MissionDeparture.objects.filter(
                user=request.user, at__gte=timezone.now() - timedelta(days=ENDED_DAYS)
            )
            .exclude(mission__members__user=request.user)
            .select_related("mission")
            .order_by("at", "pk")
        )
        data += [
            {
                "mission_id": row.mission_id,
                "token": row.token,
                "keep_copy": row.keep_copy,
                "mission_name": row.mission.name,
                "reason": row.reason,
                "departed_at": row.at,
                "pending": False,
            }
            for row in ended
        ]
        return Response(DepartureSerializer(data, many=True).data)


class DepartureAckView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        tags=["Departures"],
        summary="Acknowledge a departure",
        description=(
            "Tell the server the device has copied this mission locally. Sync then stops sending"
            " it, and the device's synced rows for it are removed. Drain the upload queue first:"
            " uploads to the mission are refused after this. Safe to repeat; always 204."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403)},
    )
    def post(self, request, mission_id):
        acknowledge_departure(request.user, mission_id)
        return Response(status=204)
