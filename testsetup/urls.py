from django.urls import path

from .views import (
    AccountsView,
    AgreementsView,
    EmailCodeView,
    LegalView,
    LimitsView,
    MissionsView,
    PassesEndView,
    PositionsView,
    QuietRequestView,
    ResetView,
)

urlpatterns = [
    path("test-setup/missions/", MissionsView.as_view(), name="test-setup-missions"),
    path("test-setup/reset/", ResetView.as_view(), name="test-setup-reset"),
    path("test-setup/legal/", LegalView.as_view(), name="test-setup-legal"),
    path("test-setup/accounts/", AccountsView.as_view(), name="test-setup-accounts"),
    path("test-setup/email-code/", EmailCodeView.as_view(), name="test-setup-email-code"),
    path("test-setup/passes/end/", PassesEndView.as_view(), name="test-setup-passes-end"),
    path("test-setup/limits/", LimitsView.as_view(), name="test-setup-limits"),
    path("test-setup/agreements/", AgreementsView.as_view(), name="test-setup-agreements"),
    path("test-setup/quiet-request/", QuietRequestView.as_view(), name="test-setup-quiet-request"),
    path(
        "test-setup/missions/<uuid:mission_id>/positions/",
        PositionsView.as_view(),
        name="test-setup-positions",
    ),
]
