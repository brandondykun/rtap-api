from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.generics import ListAPIView
from rest_framework.pagination import CursorPagination
from rest_framework.permissions import IsAuthenticated

from accounts.identity import normalize_public_id
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.access import visible_mission_or_404
from missions.models import MissionEvent
from missions.serializers import EventFilterSerializer, EventSerializer


class EventPagination(CursorPagination):
    ordering = "-id"
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 500


class MissionEventsView(ListAPIView):
    """The mission's event log, newest first. Active members only.

    `since` filters on edit time, so for "since I last looked" the reliable marker is the id
    cursor: offline edits can arrive later with older times."""

    permission_classes = [IsAuthenticated, IsEmailConfirmed]
    serializer_class = EventSerializer
    pagination_class = EventPagination

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return MissionEvent.objects.none()
        mission = visible_mission_or_404(self.request.user, self.kwargs["mission_id"])
        filters = EventFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        params = filters.validated_data
        events = MissionEvent.objects.filter(mission=mission)
        if "since" in params:
            events = events.filter(occurred_at__gte=params["since"])
        if "subject_id" in params:
            events = events.filter(subject_id=params["subject_id"])
        if "actor" in params:
            actor = normalize_public_id(params["actor"])
            events = events.filter(actor_public_id=actor) if actor else events.none()
        return events

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "since", int, description="Only events that occurred at or after this time (ms)."
            ),
            OpenApiParameter("subject_id", str, description="Only events about this row."),
            OpenApiParameter("actor", str, description="Only events by this public ID."),
        ],
        responses={200: EventSerializer(many=True), **error_responses(400, 401, 403, 404)},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)
