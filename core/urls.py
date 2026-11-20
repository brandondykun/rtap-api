from django.urls import path

from . import views, views_legal

urlpatterns = [
    path("health/", views.health, name="health"),
    path("legal/<str:kind>/", views_legal.CurrentLegalView.as_view(), name="legal-current"),
    path(
        "legal/<str:kind>/versions/",
        views_legal.LegalVersionsView.as_view(),
        name="legal-versions",
    ),
    path(
        "legal/<str:kind>/<str:version>/",
        views_legal.LegalVersionView.as_view(),
        name="legal-version",
    ),
]
