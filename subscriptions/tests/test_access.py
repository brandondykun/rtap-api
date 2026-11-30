from datetime import timedelta

import pytest
from django.utils import timezone

from core.exceptions import ApiError
from subscriptions.access import active_subscription, require_subscription
from subscriptions.tests.helpers import subscribe


def test_no_subscription(user):
    assert active_subscription(user) is None


def test_active_inside_window(user):
    s = subscribe(user, minutes=10)
    assert active_subscription(user) == s


def test_expiry_is_exclusive(user):
    s = subscribe(user, minutes=10)
    assert active_subscription(user, at=s.expires_at) is None


def test_not_started_yet(user):
    subscribe(user, starts_at=timezone.now() + timedelta(hours=1))
    assert active_subscription(user) is None


def test_latest_expiring_wins(user):
    subscribe(user, minutes=10)
    later = subscribe(user, minutes=60)
    assert active_subscription(user) == later


def test_require_subscription_returns_active(user):
    s = subscribe(user)
    assert require_subscription(user) == s


def test_require_subscription_raises_403(user):
    with pytest.raises(ApiError) as e:
        require_subscription(user)
    assert e.value.status_code == 403
    assert e.value.get_codes() == "subscription_required"


def test_lifetime_is_active_and_wins(user):
    subscribe(user, minutes=60)
    lifetime = subscribe(user)
    lifetime.expires_at = None
    lifetime.save()
    assert active_subscription(user) == lifetime


def test_op_pass_is_not_a_subscription(user):
    from subscriptions.models import Subscription

    Subscription.objects.create(
        user=user, kind="op_pass", starts_at=timezone.now(), expires_at=None
    )
    assert active_subscription(user) is None
