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
from subscriptions.entitlements import events_cutoff


class EventPagination(CursorPagination):
    ordering = "-id"
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 500


class MissionEventsView(ListAPIView):
    """The mission's event log, newest first. Active members only.

    For "since I last looked" the reliable marker is the newest event id the device has seen,
    sent back as `after_id`: ids always increase as events are received. `since` filters on
    edit time, which isn't reliable for that: offline edits can arrive later with older times."""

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
        cutoff = events_cutoff(self.request.user, mission)
        if cutoff is not None:
            events = events.filter(received_at__lt=cutoff)
        if "after_id" in params:
            events = events.filter(id__gt=params["after_id"])
        if "since" in params:
            events = events.filter(occurred_at__gte=params["since"])
        if "subject_id" in params:
            events = events.filter(subject_id=params["subject_id"])
        if "actor" in params:
            actor = normalize_public_id(params["actor"])
            events = events.filter(actor_public_id=actor) if actor else events.none()
        return events

    @extend_schema(
        tags=["Events"],
        summary="Mission event log",
        description=(
            "Everything that has happened in the mission, newest first: map items, overlays and"
            " their links created, changed or deleted (with which fields changed), the mission"
            " renamed, and members and invites coming and going. Each event names who did it."
            " Active members only. Without a subscription, only events received before the"
            " subscription last ended are returned (none if there never was one)."
            " Cursor paginated (`next`/`previous` links, 100 per page by default)."
            " To catch up, send the newest event id you have seen as `after_id`."
        ),
        parameters=[
            OpenApiParameter(
                "after_id",
                int,
                description=(
                    "Only events received after the event with this id. The reliable"
                    ' "since I last looked" marker: send the newest id you have seen.'
                ),
            ),
            OpenApiParameter(
                "since",
                int,
                description=(
                    "Only events that occurred at or after this edit time (ms). Offline edits"
                    " can arrive later with older times; use after_id to catch up."
                ),
            ),
            OpenApiParameter("subject_id", str, description="Only events about this row."),
            OpenApiParameter("actor", str, description="Only events by this public ID."),
        ],
        responses={200: EventSerializer(many=True), **error_responses(400, 401, 403, 404)},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)
