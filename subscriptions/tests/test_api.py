from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.sessions import start_session
from subscriptions.models import Subscription
from subscriptions.tests.helpers import subscribe

grants_on = override_settings(SUBSCRIPTION_TEST_GRANTS=True)


def test_me_subscription_null(auth_client):
    assert auth_client.get(reverse("me")).json()["subscription"] is None


def test_me_subscription_active(auth_client, user):
    sub = subscribe(user)
    body = auth_client.get(reverse("me")).json()
    assert body["subscription"] == {
        "plan": "team",
        "source": "admin",
        "expires_at": sub.expires_at.isoformat().replace("+00:00", "Z"),
    }


def test_me_expired_is_null(auth_client, user):
    subscribe(user, starts_at=timezone.now() - timedelta(hours=2), minutes=60)
    assert auth_client.get(reverse("me")).json()["subscription"] is None


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_test_grant_off_404(auth_client, user):
    assert auth_client.post(reverse("subscription-test")).status_code == 404
    assert not Subscription.objects.filter(user=user).exists()


@grants_on
def test_test_grant_creates_10_minutes(auth_client, user):
    resp = auth_client.post(reverse("subscription-test"))
    assert resp.status_code == 201
    assert resp.json()["source"] == "dev"
    sub = Subscription.objects.get(user=user)
    assert sub.expires_at - sub.starts_at == timedelta(minutes=10)


@grants_on
def test_test_grant_keeps_active(auth_client, user):
    first = auth_client.post(reverse("subscription-test"))
    second = auth_client.post(reverse("subscription-test"))
    assert second.status_code == 200
    assert second.json()["expires_at"] == first.json()["expires_at"]
    assert Subscription.objects.filter(user=user).count() == 1


@grants_on
def test_test_grant_needs_confirmed_email(api_client, unconfirmed_user):
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    resp = api_client.post(reverse("subscription-test"))
    assert resp.status_code == 403
    assert not Subscription.objects.exists()
