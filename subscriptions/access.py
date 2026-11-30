from datetime import UTC, datetime

from django.db.models import F, Q
from django.utils import timezone

from core.exceptions import ApiError

from .models import Subscription


def _subscriptions(user):
    return Subscription.objects.filter(user=user, kind=Subscription.Kind.SUBSCRIPTION)


def active_subscription(user, at: datetime | None = None) -> Subscription | None:
    """The subscription covering `at` (default now) that expires last (one with no end first),
    or None. Op Passes are never a subscription."""
    at = at or timezone.now()
    return (
        _subscriptions(user)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=at), starts_at__lte=at)
        .order_by(F("expires_at").desc(nulls_first=True))
        .first()
    )


def op_passes(user):
    """The user's Op Passes, newest first."""
    return Subscription.objects.filter(user=user, kind=Subscription.Kind.OP_PASS).order_by(
        "-created_at"
    )


def last_ended_at(user) -> datetime | None:
    """The end of the user's most recent subscription that has ended, or None if none has."""
    return (
        _subscriptions(user)
        .filter(expires_at__lte=timezone.now())
        .order_by("-expires_at")
        .values_list("expires_at", flat=True)
        .first()
    )


def history_cutoff(user) -> datetime | None:
    """Events received before this are visible to the user; None means no limit.

    None while subscribed. Otherwise the end of their latest ended subscription, or the epoch
    (nothing visible) if they never had one."""
    if active_subscription(user) is not None:
        return None
    return last_ended_at(user) or datetime.fromtimestamp(0, tz=UTC)


def require_subscription(user) -> Subscription:
    subscription = active_subscription(user)
    if subscription is None:
        raise ApiError(
            "subscription_required",
            "A subscription is needed to sync and share missions.",
            403,
        )
    return subscription
