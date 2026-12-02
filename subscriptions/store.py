"""Store purchases (App Store, Google Play), through RevenueCat.

Each webhook event names a customer (the RevenueCat app user id is the user's `public_id`). The
server fetches that customer's current purchases and mirrors them into `Subscription` rows:
one row per subscription product (`store_ref` "sub:<product>") and one per Op Pass bought
(`store_ref` "pass:<purchase id>"). Mirroring the current state, not applying each event,
makes repeats and out-of-order delivery harmless. Access always comes from these rows.

- A subscription covers its latest period: purchase date to expiry, stretched to the end of a
  billing grace period (sharing stays on during grace), cut short at a refund. While it is set
  to renew (`renews`), its missions run on a short while past its end (see
  `entitlements.RENEWAL_WAIT`), so a renewal that reaches us late never stops them.
- An Op Pass is created unused (no expiry) and is never changed by a later sync, since starting
  a mission binds it. A refund, or the purchase vanishing from the customer, ends it now.
- A store row the customer no longer has (moved to another account by a restore) ends now.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import User

from .models import STORE_SOURCES, StoreEvent, Subscription
from .revenuecat import fetch_subscriber

logger = logging.getLogger(__name__)

Plan, Kind = Subscription.Plan, Subscription.Kind


@dataclass(frozen=True)
class Product:
    plan: str
    kind: str


def _products() -> dict[str, Product]:
    """The store product ids and what each sells. App Store subscriptions are
    rtap.<tier>.monthly / .annual; Google Play has one subscription rtap.<tier> with base plans
    monthly and annual (RevenueCat names them rtap.<tier>:monthly). Op Passes are rtap.pass.<tier>
    in both stores."""
    products = {}
    for plan in Plan.values:
        products[f"rtap.{plan}"] = Product(plan, Kind.SUBSCRIPTION)
        for period in ("monthly", "annual"):
            products[f"rtap.{plan}.{period}"] = Product(plan, Kind.SUBSCRIPTION)
    for plan in (Plan.SQUAD, Plan.PLATOON, Plan.COMPANY):
        products[f"rtap.pass.{plan}"] = Product(plan, Kind.OP_PASS)
    return products


PRODUCTS = _products()

# RevenueCat's store names, for the stores sold through.
SOURCES = {
    "app_store": Subscription.Source.APP_STORE,
    "mac_app_store": Subscription.Source.APP_STORE,
    "play_store": Subscription.Source.PLAY_STORE,
}
# RevenueCat's Test Store (purchases on a development build, no real store): only where test
# grants are on, so a Test Store purchase never gives access in production.
TEST_STORE = "test_store"


def _source(store: str):
    if store == TEST_STORE:
        return Subscription.Source.TEST_STORE if settings.SUBSCRIPTION_TEST_GRANTS else None
    return SOURCES.get(store)


REFUND = "CUSTOMER_SUPPORT"


def product(product_id: str) -> Product | None:
    """What a product id sells; a Google Play id may carry its base plan (rtap.squad:monthly)."""
    return PRODUCTS.get(product_id) or PRODUCTS.get(product_id.split(":", 1)[0])


PERIODS = ("monthly", "annual")


def period(product_id: str) -> str | None:
    """How often a store subscription renews (rtap.squad.monthly, rtap.squad:annual); None for
    anything else (a grant, a pass)."""
    end = re.split(r"[.:]", product_id)[-1] if product_id else ""
    return end if end in PERIODS else None


def _when(value) -> datetime | None:
    return parse_datetime(value) if isinstance(value, str) else None


def _later(*values: datetime | None) -> datetime | None:
    return max((v for v in values if v is not None), default=None)


def _end_now(row: Subscription, now: datetime) -> None:
    """End a store row now (a pass not yet used, too); one already over stays as it was."""
    if row.expires_at is None or row.expires_at > now or row.renews:
        row.expires_at = min(row.expires_at or now, now)
        row.renews = False
        row.save(update_fields=["expires_at", "renews"])


def _note(entry: dict) -> str:
    return "RevenueCat sandbox" if entry.get("is_sandbox") else "RevenueCat"


def _sync_subscription(user, key: str, entry: dict, now: datetime) -> str | None:
    plan_id = entry.get("product_plan_identifier")
    product_id = f"{key}:{plan_id}" if plan_id else key
    sold, source = product(product_id), _source(entry.get("store", ""))
    starts_at = _when(entry.get("purchase_date"))
    if sold is None or sold.kind != Kind.SUBSCRIPTION or source is None or starts_at is None:
        logger.warning("Store subscription %s (%s) not mirrored", product_id, entry.get("store"))
        return None
    expires_at = _when(entry.get("expires_date"))
    if expires_at is not None:
        expires_at = _later(expires_at, _when(entry.get("grace_period_expires_date")))
    refunded_at = _when(entry.get("refunded_at"))
    if refunded_at is not None:
        expires_at = refunded_at if expires_at is None else min(expires_at, refunded_at)
    ref = f"sub:{key}"
    # Set to renew: not cancelled (RevenueCat notes when auto-renew was turned off), not refunded,
    # and not over. An expiry the store reports stops its missions at once.
    renews = (
        entry.get("unsubscribe_detected_at") is None
        and refunded_at is None
        and expires_at is not None
        and expires_at > now
    )
    values = {
        "plan": sold.plan,
        "source": source,
        "starts_at": starts_at,
        "expires_at": expires_at,
        "store_product_id": product_id,
        "store_transaction_id": str(entry.get("store_transaction_id") or ""),
        "note": _note(entry),
        "renews": renews,
    }
    row = Subscription.objects.filter(user=user, store_ref=ref).first()
    if row is None:
        Subscription.objects.create(user=user, kind=Kind.SUBSCRIPTION, store_ref=ref, **values)
    elif any(getattr(row, field) != value for field, value in values.items()):
        for field, value in values.items():
            setattr(row, field, value)
        row.save()
    return ref


def _sync_passes(user, key: str, entries) -> list[str]:
    sold = product(key)
    if sold is None or sold.kind != Kind.OP_PASS:
        logger.warning("Store purchase %s not mirrored", key)
        return []
    refs = []
    for entry in entries if isinstance(entries, list) else []:
        source = _source(entry.get("store", ""))
        bought_at = _when(entry.get("purchase_date"))
        if not entry.get("id") or source is None or bought_at is None:
            continue
        ref = f"pass:{entry['id']}"
        Subscription.objects.get_or_create(
            user=user,
            store_ref=ref,
            defaults={
                "plan": sold.plan,
                "kind": Kind.OP_PASS,
                "source": source,
                "starts_at": bought_at,
                "expires_at": None,
                "store_product_id": key,
                "store_transaction_id": str(entry.get("store_transaction_id") or ""),
                "note": _note(entry),
            },
        )
        refs.append(ref)
    return refs


def sync_customer(user, subscriber: dict, now: datetime | None = None) -> None:
    """Make the user's store rows match RevenueCat's customer record."""
    now = now or timezone.now()
    with transaction.atomic():
        # One sync per user at a time: two events for the same customer can't both create a row.
        User.objects.select_for_update().filter(pk=user.pk).first()
        seen = set()
        for key, entry in (subscriber.get("subscriptions") or {}).items():
            if isinstance(entry, dict):
                seen.add(_sync_subscription(user, key, entry, now))
        for key, entries in (subscriber.get("non_subscriptions") or {}).items():
            seen.update(_sync_passes(user, key, entries))
        gone = Subscription.objects.filter(user=user, source__in=STORE_SOURCES).exclude(
            store_ref__in=seen - {None}
        )
        for row in gone:
            _end_now(row, now)


def refresh_customer(user) -> None:
    """Fetch the user's purchases from RevenueCat and mirror them (raises RevenueCatError)."""
    sync_customer(user, fetch_subscriber(user.public_id))


def _customer_ids(event: dict) -> set[str]:
    ids = {event.get("app_user_id"), event.get("original_app_user_id")}
    for field in ("aliases", "transferred_from", "transferred_to"):
        values = event.get(field)
        if isinstance(values, list):
            ids.update(values)
    return {i for i in ids if isinstance(i, str) and i}


def _end_refunded_pass(event: dict, now: datetime) -> None:
    """A refunded Op Pass ends now, used or not. Matched on the store's transaction id, since the
    customer record may still list the purchase."""
    if event.get("type") != "CANCELLATION" or event.get("cancel_reason") != REFUND:
        return
    sold = product(event.get("product_id") or "")
    transaction_id = event.get("transaction_id")
    if sold is None or sold.kind != Kind.OP_PASS or not transaction_id:
        return
    refunded = Subscription.objects.filter(
        kind=Kind.OP_PASS, source__in=STORE_SOURCES, store_transaction_id=str(transaction_id)
    )
    for row in refunded:
        _end_now(row, now)


def process_event(payload: dict, fetch=None, *, again: bool = False) -> StoreEvent:
    """Record a webhook event and mirror the purchases of every account it names; `fetch` gets a
    customer (default: RevenueCat's API). A repeat of a processed event does nothing, unless
    `again` (the admin's "Process again"). Raises RevenueCatError when a customer can't be
    fetched; the event is kept with the error, and the delivery is retried."""
    fetch = fetch or fetch_subscriber
    event = payload["event"]
    record, _ = StoreEvent.objects.get_or_create(
        id=str(event["id"]),
        defaults={
            "type": str(event.get("type", "")),
            "environment": str(event.get("environment") or ""),
            "app_user_id": str(event.get("app_user_id") or ""),
            "payload": payload,
        },
    )
    if record.processed_at is not None and not again:
        return record
    now = timezone.now()
    users = User.objects.filter(public_id__in=_customer_ids(event))
    try:
        for user in users:
            sync_customer(user, fetch(user.public_id), now)
    except Exception as error:
        record.error = str(error) or type(error).__name__
        record.save(update_fields=["error"])
        raise
    _end_refunded_pass(event, now)
    record.processed_at = now
    record.error = "" if users else "No account matches this customer."
    record.save(update_fields=["processed_at", "error"])
    return record
