from datetime import timedelta
from unittest import mock

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from missions.tests.conftest import client_for, make_mission, make_user
from subscriptions.models import Subscription

URL = "test-setup-passes-end"
ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev"}))


def test_pass(user, *, mission=None, hours=72):
    now = timezone.now()
    return Subscription.objects.create(
        user=user,
        plan="platoon",
        kind=Subscription.Kind.OP_PASS,
        source=Subscription.Source.DEV,
        starts_at=now,
        mission=mission,
        expires_at=now + timedelta(hours=hours) if mission else None,
    )


test_pass.__test__ = False


@pytest.mark.django_db
@ON
def test_ends_the_callers_passes_in_use_now_and_leaves_unused_ones():
    me, other = make_user("t1@x.dev"), make_user("o@x.dev")
    mission = make_mission(me)
    in_use, unused = test_pass(me, mission=mission), test_pass(me)
    theirs = test_pass(other, mission=make_mission(other))
    with mock.patch("testsetup.views.host_cover_changed") as changed:
        res = client_for(me).post(reverse(URL))
    assert res.status_code == 204
    for row in (in_use, unused, theirs):
        row.refresh_from_db()
    assert in_use.expires_at <= timezone.now()
    assert unused.expires_at is None
    assert theirs.expires_at > timezone.now()
    changed.assert_called_once_with(me.pk)


@pytest.mark.django_db
@ON
def test_with_seconds_the_pass_runs_out_that_far_ahead():
    me = make_user("t1@x.dev")
    in_use = test_pass(me, mission=make_mission(me))
    res = client_for(me).post(reverse(URL), {"seconds": 20}, format="json")
    assert res.status_code == 204
    in_use.refresh_from_db()
    left = (in_use.expires_at - timezone.now()).total_seconds()
    assert 15 < left <= 20


@pytest.mark.django_db
@ON
@pytest.mark.parametrize("seconds", [True, -1, 3601, "5"])
def test_refuses_seconds_that_are_not_a_small_whole_number(seconds):
    me = make_user("t1@x.dev")
    res = client_for(me).post(reverse(URL), {"seconds": seconds}, format="json")
    assert res.status_code == 400
