from datetime import datetime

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


def require_subscription(user) -> Subscription:
    subscription = active_subscription(user)
    if subscription is None:
        raise ApiError(
            "subscription_required",
            "A subscription is needed to sync and share missions.",
            403,
        )
    return subscription
