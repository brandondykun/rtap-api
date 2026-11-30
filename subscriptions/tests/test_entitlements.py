from datetime import timedelta

import pytest
from django.utils import timezone

from core.exceptions import ApiError
from core.models import SiteSettings
from missions.models import MissionInvite
from missions.tests.conftest import make_mission, make_user
from subscriptions import entitlements
from subscriptions.tests.helpers import subscribe

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    return make_user("owner@example.com")


@pytest.fixture
def free():
    return make_user("free@example.com", subscribed=False)


def _refused_with(exc_info, code):
    assert exc_info.value.get_codes() == code


def test_join_needs_a_subscription(owner, free):
    entitlements.require_can_join(owner)
    with pytest.raises(ApiError) as exc:
        entitlements.require_can_join(free)
    _refused_with(exc, "subscription_required")


def test_sync_pass_lasts_until_the_subscription_ends(free):
    subscription = subscribe(free, minutes=30)
    assert entitlements.sync_pass_until(free) == subscription.expires_at


def test_no_sync_pass_without_a_subscription(free):
    with pytest.raises(ApiError) as exc:
        entitlements.sync_pass_until(free)
    _refused_with(exc, "subscription_required")


def test_upload_needs_a_subscription(owner, free):
    entitlements.require_can_upload(owner)
    with pytest.raises(ApiError):
        entitlements.require_can_upload(free)


def test_owner_edits_always_count(owner, free):
    mission = make_mission(free)
    assert entitlements.edit_counts(free, mission, timezone.now(), owner=True)


def test_member_edit_counts_only_while_subscribed(owner, free):
    mission = make_mission(owner, members=[free])
    subscription = subscribe(free, minutes=10)
    inside = subscription.starts_at + timedelta(minutes=5)
    after = subscription.expires_at + timedelta(minutes=1)
    assert entitlements.edit_counts(free, mission, inside, owner=False)
    assert not entitlements.edit_counts(free, mission, after, owner=False)


def test_live_needs_the_users_own_subscription(owner, free):
    mission = make_mission(owner, members=[free])
    assert entitlements.can_share_live(owner, mission).allowed
    refused = entitlements.can_share_live(free, mission)
    assert not refused.allowed
    assert refused.code == "subscription_required"


def test_events_cutoff_follows_the_users_subscription(owner, free):
    mission = make_mission(owner, members=[free])
    assert entitlements.events_cutoff(owner, mission) is None
    assert entitlements.events_cutoff(free, mission) is not None


def test_seat_cap_is_the_site_setting(owner):
    SiteSettings(max_mission_seats=7).save()
    assert entitlements.seat_cap(make_mission(owner)) == 7


def test_free_seat_counts_members_and_invites(owner, free):
    SiteSettings(max_mission_seats=3).save()
    mission = make_mission(owner, members=[free])
    entitlements.require_free_seat(mission)
    MissionInvite.objects.create(
        mission=mission, invited_user=make_user("third@example.com"), invited_by=owner
    )
    with pytest.raises(ApiError) as exc:
        entitlements.require_free_seat(mission)
    _refused_with(exc, "mission_full")


def test_decision_raises_its_code():
    with pytest.raises(ApiError) as exc:
        entitlements.Decision(False, "nope", "Not allowed.").raise_if_refused()
    _refused_with(exc, "nope")
    entitlements.ALLOWED.raise_if_refused()


def test_tier_seats_come_from_site_settings():
    SiteSettings(platoon_seats=40).save()
    assert entitlements.tier_seats("squad") == 9
    assert entitlements.tier_seats("platoon") == 40
