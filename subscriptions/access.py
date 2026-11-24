from datetime import UTC, datetime

from django.utils import timezone

from core.exceptions import ApiError

from .models import Subscription


def active_subscription(user, at: datetime | None = None) -> Subscription | None:
    """The subscription covering `at` (default now) that expires last, or None."""
    at = at or timezone.now()
    return (
        Subscription.objects.filter(user=user, starts_at__lte=at, expires_at__gt=at)
        .order_by("-expires_at")
        .first()
    )


def history_cutoff(user) -> datetime | None:
    """Events received before this are visible to the user; None means no limit.

    None while subscribed. Otherwise the end of their latest ended subscription, or the epoch
    (nothing visible) if they never had one."""
    if active_subscription(user) is not None:
        return None
    now = timezone.now()
    last_end = (
        Subscription.objects.filter(user=user, expires_at__lte=now)
        .order_by("-expires_at")
        .values_list("expires_at", flat=True)
        .first()
    )
    return last_end or datetime.fromtimestamp(0, tz=UTC)


def require_subscription(user) -> Subscription:
    subscription = active_subscription(user)
    if subscription is None:
        raise ApiError(
            "subscription_required",
            "A subscription is needed to sync and share missions.",
            403,
        )
    return subscription
