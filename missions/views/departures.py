from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.lifecycle import acknowledge_departure
from missions.models import MissionMember
from missions.serializers import DepartureSerializer

BASE_PERMISSIONS = [IsAuthenticated, IsEmailConfirmed]


class MyDeparturesView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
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
                "mission_name": row.mission.name,
                "reason": row.departure_reason,
                "departed_at": row.departed_at,
            }
            for row in rows
        ]
        return Response(DepartureSerializer(data, many=True).data)


class DepartureAckView(APIView):
    permission_classes = BASE_PERMISSIONS

    @extend_schema(
        request=None,
        responses={204: None, **error_responses(401, 403)},
    )
    def post(self, request, mission_id):
        acknowledge_departure(request.user, mission_id)
        return Response(status=204)
