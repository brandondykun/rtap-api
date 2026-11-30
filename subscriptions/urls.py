from django.urls import path

from .views import TestOpPassView, TestSubscriptionView

urlpatterns = [
    path("subscriptions/test/", TestSubscriptionView.as_view(), name="subscription-test"),
    path("subscriptions/test/pass/", TestOpPassView.as_view(), name="subscription-test-pass"),
]
