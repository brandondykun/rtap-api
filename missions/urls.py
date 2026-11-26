from django.db import transaction
from django.urls import path

from .views import departures, events, invites, members, settings, sync_token, upload

urlpatterns = [
    path(
        "missions/<uuid:mission_id>/invites/",
        invites.MissionInvitesView.as_view(),
        name="mission-invites",
    ),
    path(
        "missions/<uuid:mission_id>/invites/<uuid:invite_id>/",
        invites.MissionInviteDetailView.as_view(),
        name="mission-invite-detail",
    ),
    path("invites/", invites.MyInvitesView.as_view(), name="my-invites"),
    path(
        "invites/<uuid:invite_id>/accept/", invites.InviteAcceptView.as_view(), name="invite-accept"
    ),
    path(
        "invites/<uuid:invite_id>/decline/",
        invites.InviteDeclineView.as_view(),
        name="invite-decline",
    ),
    path(
        "missions/<uuid:mission_id>/members/",
        members.MissionMembersView.as_view(),
        name="mission-members",
    ),
    path(
        "missions/<uuid:mission_id>/leave/",
        members.MissionLeaveView.as_view(),
        name="mission-leave",
    ),
    path(
        "missions/<uuid:mission_id>/members/<str:public_id>/remove/",
        members.MissionMemberRemoveView.as_view(),
        name="mission-member-remove",
    ),
    path(
        "missions/<uuid:mission_id>/settings/",
        settings.MissionSettingsView.as_view(),
        name="mission-settings",
    ),
    path(
        "missions/<uuid:mission_id>/join-code/",
        settings.JoinCodeView.as_view(),
        name="mission-join-code",
    ),
    path(
        "missions/<uuid:mission_id>/join-code/reset/",
        settings.JoinCodeResetView.as_view(),
        name="mission-join-code-reset",
    ),
    path(
        "missions/<uuid:mission_id>/events/",
        events.MissionEventsView.as_view(),
        name="mission-events",
    ),
    path("departures/", departures.MyDeparturesView.as_view(), name="my-departures"),
    path(
        "departures/<uuid:mission_id>/ack/",
        departures.DepartureAckView.as_view(),
        name="departure-ack",
    ),
    path("sync/token/", sync_token.SyncTokenView.as_view(), name="sync-token"),
    # Never inside a request-wide transaction: a refused batch is rolled back, but the stored
    # copy of it (RefusedUpload) must commit.
    path(
        "sync/upload/",
        transaction.non_atomic_requests(upload.SyncUploadView.as_view()),
        name="sync-upload",
    ),
]
