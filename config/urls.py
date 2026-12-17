from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from accounts import email_preview

urlpatterns = [
    path(settings.DJANGO_ADMIN_PATH, admin.site.urls),
    path("api/v1/", include("core.urls")),
    path("api/v1/", include("accounts.urls")),
    path("api/v1/", include("missions.urls")),
    path("api/v1/", include("subscriptions.urls")),
    path("api/v1/", include("live.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    # Development only: 404 unless DJANGO_DEBUG.
    path("dev/emails/", email_preview.index, name="dev-emails"),
    path("dev/emails/<str:name>/", email_preview.detail, name="dev-email"),
]

# Staging only: the test-setup routes exist only when TEST_SETUP_ENABLED is on at startup, so a
# server with it off answers exactly as for a path that never existed (the views also check it).
if settings.TEST_SETUP_ENABLED:
    urlpatterns.append(path("api/v1/", include("testsetup.urls")))
