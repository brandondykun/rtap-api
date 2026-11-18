from django.urls import path

from .views import invites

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
]
