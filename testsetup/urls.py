from django.urls import path

from .views import LegalView, MissionsView, ResetView

urlpatterns = [
    path("test-setup/missions/", MissionsView.as_view(), name="test-setup-missions"),
    path("test-setup/reset/", ResetView.as_view(), name="test-setup-reset"),
    path("test-setup/legal/", LegalView.as_view(), name="test-setup-legal"),
]
