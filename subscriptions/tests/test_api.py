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
        "plan": "squad",
        "source": "admin",
        "expires_at": sub.expires_at.isoformat().replace("+00:00", "Z"),
        "seats": 9,
        "period": None,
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


# Tiers, lifetime grants and Op Passes


def test_me_lifetime_subscription_has_no_end(auth_client, user):
    Subscription.objects.create(
        user=user, plan="company", starts_at=timezone.now(), expires_at=None
    )
    body = auth_client.get(reverse("me")).json()["subscription"]
    assert body["plan"] == "company"
    assert body["expires_at"] is None
    assert body["seats"] == 120


def test_me_lists_op_passes_but_they_are_not_a_subscription(auth_client, user):
    Subscription.objects.create(
        user=user, plan="platoon", kind="op_pass", starts_at=timezone.now(), expires_at=None
    )
    body = auth_client.get(reverse("me")).json()
    assert body["subscription"] is None
    assert [(p["plan"], p["seats"]) for p in body["op_passes"]] == [("platoon", 30)]


@grants_on
def test_test_grant_defaults_to_battalion(auth_client):
    resp = auth_client.post(reverse("subscription-test"))
    assert resp.json()["plan"] == "battalion"
    assert resp.json()["seats"] == 300


@grants_on
def test_test_grant_on_another_plan_replaces_it(auth_client, user):
    auth_client.post(reverse("subscription-test"), {"plan": "squad"}, format="json")
    resp = auth_client.post(reverse("subscription-test"), {"plan": "platoon"}, format="json")
    assert resp.status_code == 201
    assert auth_client.get(reverse("me")).json()["subscription"]["plan"] == "platoon"
    now = timezone.now()
    assert Subscription.objects.filter(user=user, expires_at__gt=now).count() == 1


@grants_on
def test_test_grant_with_minutes_lapses(auth_client, user):
    resp = auth_client.post(reverse("subscription-test"), {"minutes": 1}, format="json")
    assert resp.status_code == 201
    sub = Subscription.objects.get(user=user)
    assert sub.expires_at - sub.starts_at == timedelta(minutes=1)


@grants_on
def test_test_grant_rejects_an_unknown_plan(auth_client):
    resp = auth_client.post(reverse("subscription-test"), {"plan": "team"}, format="json")
    assert resp.status_code == 400


@grants_on
def test_turning_off_ends_a_dev_grant_with_no_end(auth_client, user):
    Subscription.objects.create(user=user, source="dev", starts_at=timezone.now(), expires_at=None)
    auth_client.delete(reverse("subscription-test"))
    assert auth_client.get(reverse("me")).json()["subscription"] is None


@grants_on
def test_test_pass_add_and_remove(auth_client, user):
    resp = auth_client.post(reverse("subscription-test-pass"), {"plan": "company"}, format="json")
    assert resp.status_code == 201
    assert resp.json()["seats"] == 120
    admin_pass = Subscription.objects.create(
        user=user, plan="squad", kind="op_pass", starts_at=timezone.now()
    )
    assert auth_client.delete(reverse("subscription-test-pass")).status_code == 204
    assert list(Subscription.objects.filter(user=user)) == [admin_pass]


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_test_pass_off_404(auth_client):
    assert auth_client.post(reverse("subscription-test-pass")).status_code == 404
