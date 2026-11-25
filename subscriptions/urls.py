from django.urls import path

from .views import TestSubscriptionView

urlpatterns = [
    path("subscriptions/test/", TestSubscriptionView.as_view(), name="subscription-test"),
]
