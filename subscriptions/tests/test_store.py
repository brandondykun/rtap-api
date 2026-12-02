"""Store purchases through RevenueCat: the webhook mirrors each customer's current purchases."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from missions.models import Mission
from missions.sharing import start_mission
from missions.tests.conftest import client_for, make_mission, make_user
from subscriptions import entitlements, store, store_fixtures
from subscriptions import revenuecat as revenuecat_api
from subscriptions.access import active_subscription
from subscriptions.models import StoreEvent, Subscription
from subscriptions.revenuecat import RevenueCatError

pytestmark = pytest.mark.django_db

AUTH = "Bearer test-webhook-secret"
URL = "/api/v1/subscriptions/revenuecat/"
webhook_on = override_settings(REVENUECAT_WEBHOOK_AUTH=AUTH)


class FakeRevenueCat:
    """RevenueCat's REST API: the customer record per app user id, and who was asked for."""

    def __init__(self):
        self.customers, self.asked = {}, []

    def __call__(self, app_user_id):
        self.asked.append(app_user_id)
        if app_user_id not in self.customers:
            raise RevenueCatError("RevenueCat answered 500.")
        return self.customers[app_user_id]


@pytest.fixture
def revenuecat(monkeypatch):
    fake = FakeRevenueCat()
    monkeypatch.setattr(store, "fetch_subscriber", fake)
    return fake


@pytest.fixture
def buyer():
    return make_user("buyer@example.com", subscribed=False)


def deliver(api_client, revenuecat, name, user, *, now=None, fresh_id=True):
    """POST a fixture's event, with RevenueCat answering the fixture's customer record."""
    webhook, subscriber = store_fixtures.load(name, user=user.public_id, now=now, fresh_id=fresh_id)
    revenuecat.customers[user.public_id] = subscriber
    return api_client.post(URL, webhook, format="json", HTTP_AUTHORIZATION=AUTH)


def store_rows(user):
    return Subscription.objects.filter(user=user, source__in=("app_store", "play_store"))


@override_settings(REVENUECAT_WEBHOOK_AUTH="")
def test_webhook_is_off_without_a_secret(api_client):
    assert api_client.post(URL, {}, format="json", HTTP_AUTHORIZATION="").status_code == 404


@webhook_on
def test_webhook_refuses_a_wrong_authorization(api_client, revenuecat, buyer):
    webhook, _ = store_fixtures.load("squad_purchase", user=buyer.public_id)
    resp = api_client.post(URL, webhook, format="json", HTTP_AUTHORIZATION="Bearer nope")
    assert resp.status_code == 401
    assert not StoreEvent.objects.exists()


@webhook_on
def test_webhook_refuses_a_body_without_an_event(api_client):
    resp = api_client.post(URL, {"api_version": "1.0"}, format="json", HTTP_AUTHORIZATION=AUTH)
    assert resp.status_code == 400


@webhook_on
def test_a_purchase_grants_the_tier(api_client, revenuecat, buyer):
    resp = deliver(api_client, revenuecat, "squad_purchase", buyer)
    assert resp.status_code == 200
    sub = active_subscription(buyer)
    assert (sub.plan, sub.source, sub.store_product_id) == (
        "squad",
        "app_store",
        "rtap.squad.monthly",
    )
    assert sub.expires_at - timezone.now() > timedelta(days=29)
    assert sub.note == "RevenueCat sandbox"
    event = StoreEvent.objects.get()
    assert event.processed_at is not None and event.app_user_id == buyer.public_id


@webhook_on
def test_a_repeat_delivery_changes_nothing(api_client, revenuecat, buyer):
    now = timezone.now()
    deliver(api_client, revenuecat, "squad_purchase", buyer, now=now, fresh_id=False)
    resp = deliver(api_client, revenuecat, "squad_purchase", buyer, now=now, fresh_id=False)
    assert resp.status_code == 200
    assert revenuecat.asked == [buyer.public_id]
    assert store_rows(buyer).count() == 1


@webhook_on
def test_a_renewal_extends_the_same_row(api_client, revenuecat, buyer):
    deliver(
        api_client, revenuecat, "squad_purchase", buyer, now=timezone.now() - timedelta(days=30)
    )
    deliver(api_client, revenuecat, "squad_renewal", buyer)
    assert store_rows(buyer).count() == 1
    assert active_subscription(buyer).expires_at - timezone.now() > timedelta(days=29)


@webhook_on
def test_events_out_of_order_end_in_the_current_state(api_client, revenuecat, buyer):
    """An old event delivered late still mirrors what RevenueCat says now."""
    renewal, current = store_fixtures.load("squad_renewal", user=buyer.public_id)
    revenuecat.customers[buyer.public_id] = current
    api_client.post(URL, renewal, format="json", HTTP_AUTHORIZATION=AUTH)
    late, _ = store_fixtures.load(
        "squad_purchase", user=buyer.public_id, now=timezone.now() - timedelta(days=30)
    )
    api_client.post(URL, late, format="json", HTTP_AUTHORIZATION=AUTH)
    assert active_subscription(buyer).expires_at - timezone.now() > timedelta(days=29)


@webhook_on
def test_turning_off_auto_renew_keeps_it_until_the_period_ends(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "squad_cancel", buyer)
    assert active_subscription(buyer).expires_at - timezone.now() > timedelta(days=24)


@webhook_on
def test_billing_grace_keeps_sharing_on(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "squad_billing_issue", buyer)
    sub = active_subscription(buyer)
    assert sub is not None
    assert sub.expires_at - timezone.now() > timedelta(days=15)


@webhook_on
def test_expiration_ends_it(api_client, revenuecat, buyer):
    deliver(
        api_client, revenuecat, "squad_purchase", buyer, now=timezone.now() - timedelta(days=30)
    )
    deliver(api_client, revenuecat, "squad_expiration", buyer)
    assert active_subscription(buyer) is None


@webhook_on
def test_a_refund_ends_it_now(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "squad_refund", buyer)
    assert active_subscription(buyer) is None
    assert store_rows(buyer).get().expires_at <= timezone.now()


@webhook_on
def test_an_upgrade_switches_the_tier(api_client, revenuecat, buyer):
    deliver(
        api_client, revenuecat, "squad_purchase", buyer, now=timezone.now() - timedelta(days=10)
    )
    deliver(api_client, revenuecat, "upgrade_to_platoon", buyer)
    assert active_subscription(buyer).plan == "platoon"
    assert store_rows(buyer).count() == 2


@webhook_on
def test_a_google_play_base_plan_maps_to_its_tier(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "play_platoon_purchase", buyer)
    sub = active_subscription(buyer)
    assert (sub.plan, sub.source, sub.store_product_id) == (
        "platoon",
        "play_store",
        "rtap.platoon:monthly",
    )


@webhook_on
def test_an_op_pass_purchase_adds_one_unused_pass(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    op_pass = entitlements.unused_passes(buyer).get()
    assert (op_pass.plan, op_pass.source, op_pass.store_transaction_id) == (
        "squad",
        "app_store",
        "2000000000000001",
    )
    assert active_subscription(buyer) is None


@webhook_on
def test_a_later_sync_leaves_a_used_pass_alone(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    mission = make_mission(buyer, started=False)
    start_mission(buyer, mission.pk, op_pass_id=entitlements.unused_passes(buyer).get().pk)
    bound = Subscription.objects.get(mission=mission)
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    bound.refresh_from_db()
    assert bound.mission_id == mission.pk and bound.expires_at > timezone.now()


@webhook_on
def test_a_refunded_unused_pass_cannot_be_used(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    deliver(api_client, revenuecat, "op_pass_refund", buyer)
    assert not entitlements.unused_passes(buyer).exists()
    assert not entitlements.can_share_new_mission(buyer)


@webhook_on
def test_a_refunded_pass_stops_its_mission(api_client, revenuecat, buyer):
    deliver(api_client, revenuecat, "op_pass_purchase", buyer)
    mission = make_mission(buyer, started=False)
    start_mission(buyer, mission.pk, op_pass_id=entitlements.unused_passes(buyer).get().pk)
    deliver(api_client, revenuecat, "op_pass_refund", buyer)
    assert not entitlements.is_running(Mission.objects.get(pk=mission.pk))


@webhook_on
def test_an_expired_subscription_stops_the_hosts_mission(api_client, revenuecat, buyer):
    deliver(
        api_client, revenuecat, "squad_purchase", buyer, now=timezone.now() - timedelta(days=29)
    )
    mission = make_mission(buyer)
    assert entitlements.is_running(mission)
    deliver(api_client, revenuecat, "squad_expiration", buyer)
    assert not entitlements.is_running(Mission.objects.get(pk=mission.pk))


@webhook_on
def test_a_purchase_moved_to_another_account_ends_on_the_first(api_client, revenuecat, buyer):
    """A restore on another account moves the purchase (TRANSFER): both accounts are synced."""
    other = make_user("other@example.com", subscribed=False)
    deliver(api_client, revenuecat, "squad_purchase", buyer)
    _, subscriber = store_fixtures.load("squad_purchase", user=other.public_id)
    revenuecat.customers[other.public_id] = subscriber
    revenuecat.customers[buyer.public_id] = {"subscriptions": {}, "non_subscriptions": {}}
    transfer = {
        "api_version": "1.0",
        "event": {
            "id": "transfer-1",
            "type": "TRANSFER",
            "event_timestamp_ms": int(timezone.now().timestamp() * 1000),
            "store": "APP_STORE",
            "environment": "SANDBOX",
            "transferred_from": [buyer.public_id],
            "transferred_to": [other.public_id],
        },
    }
    assert api_client.post(URL, transfer, format="json", HTTP_AUTHORIZATION=AUTH).status_code == 200
    assert active_subscription(buyer) is None
    assert active_subscription(other).plan == "squad"


@webhook_on
def test_revenuecat_down_answers_503_and_the_retry_works(api_client, revenuecat, buyer):
    webhook, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    resp = api_client.post(URL, webhook, format="json", HTTP_AUTHORIZATION=AUTH)
    assert resp.status_code == 503
    event = StoreEvent.objects.get()
    assert event.processed_at is None and "500" in event.error
    revenuecat.customers[buyer.public_id] = subscriber
    assert api_client.post(URL, webhook, format="json", HTTP_AUTHORIZATION=AUTH).status_code == 200
    event.refresh_from_db()
    assert event.processed_at is not None and event.error == ""
    assert active_subscription(buyer).plan == "squad"


@webhook_on
def test_an_event_for_no_account_is_kept_and_answered(api_client, revenuecat, buyer):
    resp = deliver(api_client, revenuecat, "test", buyer)
    assert resp.status_code == 200
    assert StoreEvent.objects.get().error == "No account matches this customer."
    assert revenuecat.asked == []


@webhook_on
def test_unknown_products_and_stores_are_not_mirrored(api_client, revenuecat, buyer):
    _, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    entry = subscriber["subscriptions"].pop("rtap.squad.monthly")
    subscriber["subscriptions"]["something.else"] = entry
    subscriber["subscriptions"]["rtap.company.monthly"] = {**entry, "store": "stripe"}
    store.sync_customer(buyer, subscriber)
    assert not store_rows(buyer).exists()


def test_sync_leaves_other_grants_alone(buyer):
    comp = Subscription.objects.create(
        user=buyer, plan="company", starts_at=timezone.now(), expires_at=None
    )
    store.sync_customer(buyer, {"subscriptions": {}, "non_subscriptions": {}})
    comp.refresh_from_db()
    assert comp.expires_at is None


def test_fixtures_move_to_now_and_name_the_user():
    now = timezone.now()
    webhook, subscriber = store_fixtures.load("squad_purchase", user="ABC123XYZ", now=now)
    event = webhook["event"]
    assert event["app_user_id"] == "ABC123XYZ" and event["id"] != "fixture-initial_purchase"
    assert abs(event["event_timestamp_ms"] - now.timestamp() * 1000) < 1000
    entry = subscriber["subscriptions"]["rtap.squad.monthly"]
    assert entry["expires_date"] == (now + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_every_fixture_loads():
    for name in store_fixtures.names():
        webhook, _ = store_fixtures.load(name, user="ABC123XYZ")
        assert webhook["event"]["type"]


@override_settings(DEBUG=True)
def test_replay_command_runs_the_webhook_code(buyer):
    out = StringIO()
    call_command("replay_store_event", "squad_purchase", "--user", buyer.email, stdout=out)
    assert active_subscription(buyer).plan == "squad"
    assert "Processed INITIAL_PURCHASE" in out.getvalue()
    call_command("replay_store_event", "upgrade_to_platoon", "--user", buyer.email, stdout=out)
    assert active_subscription(buyer).plan == "platoon"


@override_settings(DEBUG=False)
def test_replay_command_is_local_only(buyer):
    with pytest.raises(CommandError, match="local development"):
        call_command("replay_store_event", "squad_purchase", "--user", buyer.email)


def test_replay_command_resyncs_from_revenuecat(revenuecat, buyer):
    _, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    revenuecat.customers[buyer.public_id] = subscriber
    call_command("replay_store_event", "--resync", "--user", buyer.email, stdout=StringIO())
    assert active_subscription(buyer).plan == "squad"


def test_store_rows_are_read_only_in_the_admin(admin_client, buyer):
    _, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    store.sync_customer(buyer, subscriber)
    row = store_rows(buyer).get()
    resp = admin_client.get(reverse("admin:subscriptions_subscription_change", args=[row.pk]))
    assert resp.status_code == 200
    assert 'name="expires_at"' not in resp.content.decode()


def test_admin_lists_store_events_and_processes_them_again(admin_client, buyer, revenuecat):
    webhook, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    with pytest.raises(RevenueCatError):
        store.process_event(webhook)
    resp = admin_client.get(reverse("admin:subscriptions_storeevent_changelist"))
    assert resp.status_code == 200 and "INITIAL_PURCHASE" in resp.content.decode()
    revenuecat.customers[buyer.public_id] = subscriber
    admin_client.post(
        reverse("admin:subscriptions_storeevent_changelist"),
        {"action": "process_again", "_selected_action": [webhook["event"]["id"]]},
    )
    assert active_subscription(buyer).plan == "squad"


class _Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return self.body


@override_settings(REVENUECAT_API_KEY="sk_test")
def test_fetch_subscriber_asks_revenuecat(monkeypatch):
    seen = {}

    def urlopen(request, timeout):
        seen["url"], seen["auth"] = request.full_url, request.get_header("Authorization")
        return _Response(b'{"subscriber": {"subscriptions": {}}}')

    monkeypatch.setattr(revenuecat_api, "urlopen", urlopen)
    assert revenuecat_api.fetch_subscriber("AB C") == {"subscriptions": {}}
    assert seen == {
        "url": "https://api.revenuecat.com/v1/subscribers/AB%20C",
        "auth": "Bearer sk_test",
    }


@override_settings(REVENUECAT_API_KEY="")
def test_fetch_subscriber_needs_a_key():
    with pytest.raises(RevenueCatError, match="REVENUECAT_API_KEY"):
        revenuecat_api.fetch_subscriber("ABC")


@override_settings(REVENUECAT_API_KEY="sk_test")
def test_fetch_subscriber_reports_a_bad_answer(monkeypatch):
    monkeypatch.setattr(revenuecat_api, "urlopen", lambda request, timeout: _Response(b"[]"))
    with pytest.raises(RevenueCatError, match="no subscriber"):
        revenuecat_api.fetch_subscriber("ABC")


REFRESH = "/api/v1/subscriptions/refresh/"


@override_settings(REVENUECAT_API_KEY="sk_test")
def test_refresh_mirrors_my_purchases_and_answers_the_profile(revenuecat, buyer):
    _, subscriber = store_fixtures.load("squad_purchase", user=buyer.public_id)
    revenuecat.customers[buyer.public_id] = subscriber
    resp = client_for(buyer).post(REFRESH)
    assert resp.status_code == 200
    assert resp.json()["subscription"]["plan"] == "squad"
    assert resp.json()["subscription"]["source"] == "app_store"
    assert resp.json()["subscription"]["period"] == "monthly"
    assert revenuecat.asked == [buyer.public_id]


@override_settings(REVENUECAT_API_KEY="")
def test_refresh_without_purchases_set_up_is_503(buyer):
    resp = client_for(buyer).post(REFRESH)
    assert resp.status_code == 503 and resp.json()["code"] == "purchases_unavailable"


@override_settings(REVENUECAT_API_KEY="sk_test")
def test_refresh_when_revenuecat_is_down_is_503(revenuecat, buyer):
    resp = client_for(buyer).post(REFRESH)
    assert resp.status_code == 503 and resp.json()["code"] == "store_unavailable"


def test_refresh_needs_sign_in(api_client):
    assert api_client.post(REFRESH).status_code == 401


def _test_store_customer(user):
    _, subscriber = store_fixtures.load("squad_purchase", user=user.public_id)
    subscriber["subscriptions"]["rtap.squad.monthly"]["store"] = "test_store"
    return subscriber


@override_settings(SUBSCRIPTION_TEST_GRANTS=True)
def test_test_store_purchases_count_in_development(buyer):
    store.sync_customer(buyer, _test_store_customer(buyer))
    assert active_subscription(buyer).source == "test_store"


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_test_store_purchases_never_count_in_production(buyer):
    store.sync_customer(buyer, _test_store_customer(buyer))
    assert active_subscription(buyer) is None


@pytest.mark.parametrize(
    ("product_id", "expected"),
    [
        ("rtap.squad.monthly", "monthly"),
        ("rtap.company.annual", "annual"),
        ("rtap.platoon:annual", "annual"),
        ("rtap.squad", None),
        ("rtap.pass.squad", None),
        ("", None),
    ],
)
def test_period_comes_from_the_product(product_id, expected):
    assert store.period(product_id) == expected


@webhook_on
def test_a_renewing_subscription_keeps_its_missions_running_past_its_period(
    api_client, revenuecat, buyer
):
    """Set to renew, its missions run RENEWAL_WAIT past its end, for a renewal that comes late."""
    deliver(api_client, revenuecat, "squad_purchase", buyer)
    row = Subscription.objects.get(user=buyer, kind=Subscription.Kind.SUBSCRIPTION)
    assert row.renews
    mission = make_mission(buyer)
    assert entitlements.cover_end(mission) == row.expires_at + entitlements.RENEWAL_WAIT
