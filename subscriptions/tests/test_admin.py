from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from subscriptions.tests.helpers import subscribe


def test_changelist_shows_active_column(admin_client, user):
    subscribe(user)
    subscribe(user, starts_at=timezone.now() - timedelta(days=2), minutes=60)
    resp = admin_client.get(reverse("admin:subscriptions_subscription_changelist"))
    assert resp.status_code == 200
    assert "active" in resp.context["cl"].list_display
    assert user.email in resp.content.decode()


def test_active_filter(admin_client, user):
    live = subscribe(user)
    subscribe(user, starts_at=timezone.now() - timedelta(days=2), minutes=60)
    resp = admin_client.get(
        reverse("admin:subscriptions_subscription_changelist"), {"active": "yes"}
    )
    assert list(resp.context["cl"].queryset) == [live]


def test_user_page_shows_inline(admin_client, user):
    subscribe(user)
    resp = admin_client.get(reverse("admin:accounts_user_change", args=[user.pk]))
    assert resp.status_code == 200
    assert "subscriptions-TOTAL_FORMS" in resp.content.decode()
