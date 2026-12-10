from datetime import timedelta

import pytest
from django.utils import timezone

from subscriptions.inline_title import ACTIVE, EXPIRED, WAITING, inline_title, status_and_when
from subscriptions.models import Subscription

NOW = timezone.now()


def sub(kind="subscription", **kw):
    return Subscription(plan="squad", kind=kind, starts_at=NOW - timedelta(days=1), **kw)


@pytest.mark.parametrize(
    ("kind", "expires_in", "status", "when_starts"),
    [
        ("subscription", timedelta(days=30), ACTIVE, "Expires "),
        ("subscription", None, ACTIVE, "Never expires"),
        ("subscription", -timedelta(minutes=1), EXPIRED, "Expired "),
        ("op_pass", None, WAITING, "Not used yet"),
        ("op_pass", timedelta(hours=3), ACTIVE, "Expires "),
    ],
)
def test_status_and_date(kind, expires_in, status, when_starts):
    row = sub(kind, expires_at=None if expires_in is None else NOW + expires_in)
    got_status, when = status_and_when(row, NOW)
    assert got_status == status
    assert when.startswith(when_starts)


def test_not_started_yet():
    row = Subscription(plan="squad", kind="subscription", starts_at=NOW + timedelta(days=2))
    status, when = status_and_when(row, NOW)
    assert status == WAITING
    assert when.startswith("Starts ")


def test_title_names_the_access_with_its_icon_and_date():
    row = Subscription(
        plan="platoon",
        kind="subscription",
        starts_at=NOW - timedelta(days=1),
        expires_at=timezone.make_aware(timezone.datetime(2036, 11, 30, 12)),
    )
    title = str(inline_title(row, NOW))
    assert "Platoon Subscription · Expires Nov 30, 2036" in title
    assert 'title="Active"' in title and ">check_circle<" in title
