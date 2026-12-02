from datetime import timedelta

import pytest
from django.utils import timezone

from core.exceptions import ApiError
from core.models import SiteSettings
from missions.models import Mission
from missions.tests.conftest import make_mission, make_user
from subscriptions import entitlements
from subscriptions.models import Subscription
from subscriptions.tests.helpers import subscribe

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    return make_user("owner@example.com")  # Squad: 9 seats


@pytest.fixture
def free():
    return make_user("free@example.com", subscribed=False)


def _refused_with(exc_info, code):
    assert exc_info.value.get_codes() == code


def _stop(mission, **fields):
    Mission.objects.filter(pk=mission.pk).update(**fields)
    mission.refresh_from_db()


def test_a_free_member_joins_a_running_mission(owner, free):
    entitlements.require_can_join(make_mission(owner, members=[free]))


def test_join_needs_the_mission_running(owner):
    with pytest.raises(ApiError) as exc:
        entitlements.require_can_join(make_mission(owner, started=False))
    _refused_with(exc, "mission_not_running")
    assert exc.value.status_code == 409


def test_join_needs_the_host_covered(free):
    with pytest.raises(ApiError) as exc:
        entitlements.require_can_join(make_mission(free))  # started, but the host has no plan
    _refused_with(exc, "mission_not_running")


def test_join_needs_a_free_seat(owner):
    others = [make_user(f"p{i}@example.com", subscribed=False) for i in range(7)]
    mission = make_mission(owner, members=others)  # 8 of 9
    entitlements.require_can_join(mission)
    mission.members.create(user=make_user("ninth@example.com", subscribed=False))
    with pytest.raises(ApiError) as exc:
        entitlements.require_can_join(mission)
    _refused_with(exc, "mission_full")
    assert exc.value.data == {"players": 9, "seats": 9}


def test_tier_seats_set_the_cap(owner):
    SiteSettings(squad_seats=2).save()
    mission = make_mission(owner, members=[make_user("b@example.com", subscribed=False)])
    with pytest.raises(ApiError) as exc:
        entitlements.require_can_join(mission)
    _refused_with(exc, "mission_full")


def test_owner_edits_count_while_covered(owner):
    mission = make_mission(owner, started=False)
    assert entitlements.edit_counts(mission, timezone.now(), owner=True)


def test_owner_edits_need_cover(free):
    mission = make_mission(free, started=False)
    assert not entitlements.edit_counts(mission, timezone.now(), owner=True)


def _op_pass(user, mission=None, *, hours=None):
    now = timezone.now()
    return Subscription.objects.create(
        user=user,
        plan="squad",
        kind=Subscription.Kind.OP_PASS,
        mission=mission,
        starts_at=now,
        expires_at=now + timedelta(hours=hours) if hours is not None else None,
    )


def test_covered_by_subscription(owner):
    mission = make_mission(owner)
    _stop(mission, ended_at=timezone.now())
    assert entitlements.is_covered(mission)


def test_covered_by_running_pass(free):
    mission = make_mission(free, started=False)
    _stop(mission, started_at=timezone.now(), last_activity_at=timezone.now())
    _op_pass(free, mission, hours=4)
    assert entitlements.is_covered(mission)
    assert not entitlements.is_covered(mission, timezone.now() + timedelta(hours=5))


def test_not_covered_after_lapse(free):
    subscription = subscribe(free, minutes=10)
    mission = make_mission(free)
    _stop(mission, ended_at=timezone.now())
    subscription.expires_at = timezone.now() - timedelta(minutes=1)
    subscription.save()
    assert not entitlements.is_covered(mission)


def test_unused_pass_covers_never_started(free):
    """Start sharing with only a pass uploads the mission before /start/ binds the pass."""
    mission = make_mission(free, started=False)
    assert not entitlements.is_covered(mission)
    _op_pass(free)
    assert entitlements.is_covered(mission)


def test_unused_pass_does_not_cover_a_started_mission(free):
    mission = make_mission(free)
    _stop(mission, ended_at=timezone.now())
    _op_pass(free)
    assert not entitlements.is_covered(mission)


def test_member_edits_count_while_running(owner):
    mission = make_mission(owner)
    assert entitlements.edit_counts(mission, timezone.now() - timedelta(days=9), owner=False)


def test_member_edits_count_only_inside_the_latest_run(owner):
    mission = make_mission(owner)
    start = mission.started_at
    _stop(mission, ended_at=start + timedelta(hours=2))
    assert entitlements.edit_counts(mission, start + timedelta(hours=1), owner=False)
    assert not entitlements.edit_counts(mission, start + timedelta(hours=3), owner=False)
    assert not entitlements.edit_counts(mission, start - timedelta(hours=1), owner=False)


def test_a_never_started_mission_takes_no_member_edits(owner):
    mission = make_mission(owner, started=False)
    assert not entitlements.edit_counts(mission, timezone.now(), owner=False)


def test_an_idle_mission_stopped_when_it_went_idle(owner):
    mission = make_mission(owner)
    went_quiet = timezone.now() - timedelta(hours=30)
    _stop(
        mission,
        started_at=went_quiet - timedelta(hours=1),
        last_activity_at=went_quiet,
        runs_until=went_quiet + timedelta(hours=24),
    )
    assert entitlements.run_stopped_at(mission) == went_quiet + timedelta(hours=24)


def test_a_lapsed_mission_stopped_when_the_hosts_cover_ended(free):
    subscription = subscribe(free, minutes=10)
    mission = make_mission(free)
    subscription.expires_at = timezone.now() - timedelta(minutes=1)
    subscription.save()
    mission.refresh_from_db()  # the save brought its runs_until forward
    assert entitlements.sharing_state(mission) == entitlements.LAPSED
    assert entitlements.run_stopped_at(mission) == subscription.expires_at


def test_live_follows_whether_the_mission_runs(owner, free):
    mission = make_mission(owner, members=[free])
    assert entitlements.can_share_live(free, mission).allowed
    _stop(mission, ended_at=timezone.now())
    refused = entitlements.can_share_live(owner, mission)
    assert not refused.allowed
    assert refused.code == "mission_not_running"


def test_decision_raises_its_code():
    with pytest.raises(ApiError) as exc:
        entitlements.Decision(False, "nope", "Not allowed.").raise_if_refused()
    _refused_with(exc, "nope")
    entitlements.ALLOWED.raise_if_refused()


def test_tier_seats_come_from_site_settings():
    SiteSettings(platoon_seats=40).save()
    assert entitlements.tier_seats("squad") == 9
    assert entitlements.tier_seats("platoon") == 40


def test_a_store_subscription_keeps_its_missions_running_a_while_past_its_period(free):
    """Its renewal can reach the server a little after the period ends: the missions keep
    running RENEWAL_WAIT past it, so members never see sharing stop and start again."""
    subscription = subscribe(free, minutes=5, source="test_store", renews=True)
    mission = make_mission(free)
    assert mission.runs_until == subscription.expires_at + entitlements.RENEWAL_WAIT
    just_after = subscription.expires_at + timedelta(minutes=1)
    assert entitlements.is_running(mission, just_after)
    assert entitlements.mission_seats(mission, just_after) == entitlements.tier_seats("squad")
    assert entitlements.compute_runs_until(mission, just_after) == mission.runs_until
    # The renewal arrives: the next period carries it on.
    subscription.expires_at += timedelta(minutes=5)
    subscription.save()
    mission.refresh_from_db()
    assert mission.runs_until == subscription.expires_at + entitlements.RENEWAL_WAIT


def test_a_store_subscription_not_renewed_stops_its_missions_after_the_wait(free):
    subscription = subscribe(free, minutes=5, source="test_store", renews=True)
    mission = make_mission(free)
    waited = subscription.expires_at + entitlements.RENEWAL_WAIT
    after = waited + timedelta(minutes=1)
    assert entitlements.sharing_state(mission, after) == entitlements.LAPSED
    assert entitlements.run_stopped_at(mission, after) == waited
    assert entitlements.cover_end(mission, after) == waited


@pytest.mark.parametrize("source,renews", [("admin", False), ("test_store", False)])
def test_no_renewal_wait_unless_set_to_renew(free, source, renews):
    """A grant, or a store subscription cancelled or over, stops its missions at its end."""
    subscription = subscribe(free, minutes=5, source=source, renews=renews)
    mission = make_mission(free)
    assert mission.runs_until == subscription.expires_at
