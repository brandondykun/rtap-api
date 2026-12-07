from django.urls import path

from .store_views import RefreshPurchasesView, RevenueCatWebhookView
from .views import TestOpPassView, TestSubscriptionView

urlpatterns = [
    path("subscriptions/test/", TestSubscriptionView.as_view(), name="subscription-test"),
    path("subscriptions/test/pass/", TestOpPassView.as_view(), name="subscription-test-pass"),
    path(
        "subscriptions/revenuecat/",
        RevenueCatWebhookView.as_view(),
        name="subscription-revenuecat",
    ),
    path(
        "subscriptions/refresh/",
        RefreshPurchasesView.as_view(),
        name="subscription-refresh",
    ),
]
