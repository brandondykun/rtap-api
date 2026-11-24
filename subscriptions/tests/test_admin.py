from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from subscriptions.tests.helpers import subscribe


def test_changelist_shows_active_column(admin_client, user):
    subscribe(user)
    subscribe(user, starts_at=timezone.now() - timedelta(days=2), minutes=60)
    resp = admin_client.get(reverse("admin:subscriptions_subscription_changelist"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Active" in html
    assert user.email in html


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
    assert "Subscriptions" in resp.content.decode()
