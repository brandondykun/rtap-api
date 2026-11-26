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
def test_test_grant_stays_on_until_turned_off(auth_client, user):
    resp = auth_client.post(reverse("subscription-test"))
    assert resp.status_code == 201
    assert resp.json()["source"] == "dev"
    sub = Subscription.objects.get(user=user)
    assert sub.expires_at - sub.starts_at >= timedelta(days=3650)


@grants_on
def test_test_grant_keeps_active(auth_client, user):
    first = auth_client.post(reverse("subscription-test"))
    second = auth_client.post(reverse("subscription-test"))
    assert second.status_code == 200
    assert second.json()["expires_at"] == first.json()["expires_at"]
    assert Subscription.objects.filter(user=user).count() == 1


@grants_on
def test_turning_the_test_grant_off_ends_it_now(auth_client, user):
    auth_client.post(reverse("subscription-test"))
    assert auth_client.delete(reverse("subscription-test")).status_code == 204
    assert auth_client.get(reverse("me")).json()["subscription"] is None
    # On again: a new one.
    assert auth_client.post(reverse("subscription-test")).status_code == 201


@grants_on
def test_turning_the_test_grant_off_leaves_an_admin_subscription(auth_client, user):
    admin = subscribe(user)
    assert auth_client.delete(reverse("subscription-test")).status_code == 204
    admin.refresh_from_db()
    assert auth_client.get(reverse("me")).json()["subscription"]["source"] == "admin"


@grants_on
def test_turning_it_off_with_none_on_is_fine(auth_client):
    assert auth_client.delete(reverse("subscription-test")).status_code == 204


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_turning_it_off_when_grants_are_off_404(auth_client):
    assert auth_client.delete(reverse("subscription-test")).status_code == 404


@grants_on
def test_test_grant_needs_confirmed_email(api_client, unconfirmed_user):
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    resp = api_client.post(reverse("subscription-test"))
    assert resp.status_code == 403
    assert not Subscription.objects.exists()


def _z(when):
    return when.isoformat().replace("+00:00", "Z")


def test_me_subscription_ended_at_null_when_never_subscribed(auth_client):
    assert auth_client.get(reverse("me")).json()["subscription_ended_at"] is None


def test_me_subscription_ended_at_null_while_first_subscription_runs(auth_client, user):
    subscribe(user)
    assert auth_client.get(reverse("me")).json()["subscription_ended_at"] is None


def test_me_subscription_ended_at_is_the_latest_ended(auth_client, user):
    now = timezone.now()
    subscribe(user, starts_at=now - timedelta(days=10), minutes=60)
    later = subscribe(user, starts_at=now - timedelta(days=2), minutes=60)
    subscribe(user, starts_at=now - timedelta(minutes=5))  # running: hasn't ended
    assert auth_client.get(reverse("me")).json()["subscription_ended_at"] == _z(later.expires_at)
