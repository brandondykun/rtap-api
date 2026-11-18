from django.urls import path

from .views import departures, invites, members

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
    path("departures/", departures.MyDeparturesView.as_view(), name="my-departures"),
    path(
        "departures/<uuid:mission_id>/ack/",
        departures.DepartureAckView.as_view(),
        name="departure-ack",
    ),
]
