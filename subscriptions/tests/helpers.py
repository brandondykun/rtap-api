from datetime import timedelta

from django.utils import timezone

from subscriptions.models import Subscription


def subscribe(
    user, *, minutes=60 * 24 * 365, starts_at=None, source="admin", renews=False
) -> Subscription:
    starts_at = starts_at or timezone.now()
    return Subscription.objects.create(
        user=user,
        source=source,
        starts_at=starts_at,
        expires_at=starts_at + timedelta(minutes=minutes),
        renews=renews,
    )
