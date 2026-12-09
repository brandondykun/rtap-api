from django.db import transaction
from django.urls import path

from .views import (
    departures,
    dev,
    events,
    identity,
    invites,
    join_requests,
    members,
    settings,
    sharing,
    sync_token,
    upload,
)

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
        "missions/<uuid:mission_id>/me/",
        identity.MissionIdentityView.as_view(),
        name="mission-me",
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
        "missions/<uuid:mission_id>/sharing/",
        sharing.MissionSharingView.as_view(),
        name="mission-sharing",
    ),
    path(
        "missions/<uuid:mission_id>/start/",
        sharing.MissionStartView.as_view(),
        name="mission-start",
    ),
    path(
        "missions/<uuid:mission_id>/op-pass/",
        sharing.MissionAddPassView.as_view(),
        name="mission-add-pass",
    ),
    path(
        "missions/<uuid:mission_id>/end/",
        sharing.MissionEndView.as_view(),
        name="mission-end",
    ),
    path(
        "missions/<uuid:mission_id>/stop-locations/",
        sharing.MissionStopLocationsView.as_view(),
        name="mission-stop-locations",
    ),
    path(
        "missions/<uuid:mission_id>/keep-on-device/",
        sharing.MissionKeepOnDeviceView.as_view(),
        name="mission-keep-on-device",
    ),
    # Not per mission: the uuid converter keeps "dev" from matching missions/<uuid>/...
    path("missions/dev/sweep/", dev.DevSweepView.as_view(), name="missions-dev-sweep"),
    path(
        "missions/<uuid:mission_id>/dev/idle/",
        dev.DevIdleView.as_view(),
        name="mission-dev-idle",
    ),
    path(
        "missions/<uuid:mission_id>/dev/seats/",
        dev.DevSeatsView.as_view(),
        name="mission-dev-seats",
    ),
    path("join-requests/", join_requests.MyJoinRequestsView.as_view(), name="my-join-requests"),
    path(
        "join-requests/<uuid:request_id>/",
        join_requests.MyJoinRequestDetailView.as_view(),
        name="my-join-request-detail",
    ),
    path(
        "missions/<uuid:mission_id>/join-requests/",
        join_requests.MissionJoinRequestsView.as_view(),
        name="mission-join-requests",
    ),
    path(
        "missions/<uuid:mission_id>/join-requests/<uuid:request_id>/approve/",
        join_requests.JoinRequestApproveView.as_view(),
        name="join-request-approve",
    ),
    path(
        "missions/<uuid:mission_id>/join-requests/<uuid:request_id>/decline/",
        join_requests.JoinRequestDeclineView.as_view(),
        name="join-request-decline",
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
