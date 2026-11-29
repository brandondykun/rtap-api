from django.urls import path

from .views import ClearPositionView, PositionView

urlpatterns = [
    path("missions/<uuid:mission_id>/position/", PositionView.as_view(), name="live-position"),
    path("live/position/", ClearPositionView.as_view(), name="live-position-clear"),
]
