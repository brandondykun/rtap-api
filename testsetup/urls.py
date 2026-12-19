from django.urls import path

from .views import (
    AccountsView,
    EmailCodeView,
    LegalView,
    MissionsView,
    PositionsView,
    ResetView,
)

urlpatterns = [
    path("test-setup/missions/", MissionsView.as_view(), name="test-setup-missions"),
    path("test-setup/reset/", ResetView.as_view(), name="test-setup-reset"),
    path("test-setup/legal/", LegalView.as_view(), name="test-setup-legal"),
    path("test-setup/accounts/", AccountsView.as_view(), name="test-setup-accounts"),
    path("test-setup/email-code/", EmailCodeView.as_view(), name="test-setup-email-code"),
    path(
        "test-setup/missions/<uuid:mission_id>/positions/",
        PositionsView.as_view(),
        name="test-setup-positions",
    ),
]
