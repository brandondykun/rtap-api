from django.urls import path

from .views import TestOpPassView, TestSubscriptionView
from .webhooks import RevenueCatWebhookView

urlpatterns = [
    path("subscriptions/test/", TestSubscriptionView.as_view(), name="subscription-test"),
    path("subscriptions/test/pass/", TestOpPassView.as_view(), name="subscription-test-pass"),
    path(
        "subscriptions/revenuecat/",
        RevenueCatWebhookView.as_view(),
        name="subscription-revenuecat",
    ),
]
