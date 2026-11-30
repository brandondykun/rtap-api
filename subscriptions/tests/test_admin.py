from datetime import UTC, datetime, timedelta

from django.urls import reverse
from django.utils import timezone

from subscriptions.admin import add_months
from subscriptions.models import Subscription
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


ADD_URL = "admin:subscriptions_subscription_add"


def _grant(admin_client, user, **fields):
    data = {"user": user.pk, "plan": "platoon", "kind": "subscription", "length": "1"}
    return admin_client.post(reverse(ADD_URL), {**data, **fields})


def test_add_page_offers_lengths(admin_client):
    page = admin_client.get(reverse(ADD_URL)).content.decode()
    assert "Lifetime (never ends)" in page
    assert "12 months" in page


def test_grant_months_from_now(admin_client, user):
    assert _grant(admin_client, user, length="3").status_code == 302
    grant = Subscription.objects.get(user=user)
    assert grant.source == "admin"
    assert grant.plan == "platoon"
    assert grant.expires_at == add_months(grant.starts_at, 3)
    assert abs(grant.starts_at - timezone.now()) < timedelta(minutes=1)


def test_grant_lifetime(admin_client, user):
    _grant(admin_client, user, length="lifetime", plan="battalion")
    grant = Subscription.objects.get(user=user)
    assert grant.expires_at is None


def test_grant_op_pass_has_no_end(admin_client, user):
    _grant(admin_client, user, kind="op_pass", length="6")
    grant = Subscription.objects.get(user=user)
    assert (grant.kind, grant.expires_at) == ("op_pass", None)


def test_end_now_action(admin_client, user):
    running = subscribe(user)
    lifetime = Subscription.objects.create(user=user, starts_at=timezone.now(), expires_at=None)
    admin_client.post(
        reverse("admin:subscriptions_subscription_changelist"),
        {"action": "end_now_selected", "_selected_action": [running.pk, lifetime.pk]},
    )
    for sub in (running, lifetime):
        sub.refresh_from_db()
        assert sub.expires_at <= timezone.now()


def test_add_months_keeps_the_day_or_uses_the_last():
    jan_31 = datetime(2026, 1, 31, 9, tzinfo=UTC)
    assert add_months(jan_31, 1) == datetime(2026, 2, 28, 9, tzinfo=UTC)
    assert add_months(datetime(2026, 11, 15, tzinfo=UTC), 3) == datetime(2027, 2, 15, tzinfo=UTC)
