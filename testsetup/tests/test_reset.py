from datetime import date, timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.terms import needs_terms
from accounts.tests.helpers import publish
from core.models import LegalDocument
from missions.lifecycle import delete_mission
from missions.models import (
    DeletedRow,
    Mission,
    MissionDeparture,
    MissionInvite,
    MissionJoinRequest,
    MissionMember,
)
from missions.tests.conftest import client_for, make_mission, make_user
from subscriptions.models import Subscription
from testsetup import services

URL = "test-setup-reset"
ON = override_settings(
    TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"u1@x.dev", "u2@x.dev"})
)


def reset(user):
    return client_for(user).post(reverse(URL), {}, format="json")


@pytest.fixture
def users():
    return make_user("u1@x.dev"), make_user("u2@x.dev")


@pytest.mark.django_db
@ON
def test_removes_owned_missions_completely(users):
    u1, u2 = users
    shared = make_mission(u1, members=[u2])
    soft = make_mission(u1, members=[u2], started=False)
    delete_mission(soft, actor=u1)
    assert Mission.objects.get(pk=soft.pk).deleted_at is not None
    assert reset(u1).status_code == 204
    ids = [shared.pk, soft.pk]
    assert not Mission.objects.filter(pk__in=ids).exists()
    assert not MissionMember.objects.filter(mission_id__in=ids).exists()
    assert not MissionDeparture.objects.filter(mission_id__in=ids).exists()
    for mission_id in ids:
        assert DeletedRow.objects.filter(pk=mission_id, table="missions").exists()


@pytest.mark.django_db
@ON
def test_leaves_others_missions(users, monkeypatch):
    u1, u2 = users
    mission = make_mission(u2, members=[u1])
    cleared = []
    monkeypatch.setattr(
        services.live_hooks, "member_left", lambda m, p: cleared.append((str(m), p))
    )
    assert reset(u1).status_code == 204
    assert not MissionMember.objects.filter(mission=mission, user=u1).exists()
    assert not MissionDeparture.objects.filter(user=u1).exists()
    assert Mission.objects.filter(pk=mission.pk, deleted_at__isnull=True).exists()
    assert MissionMember.objects.filter(mission=mission, user=u2).exists()
    assert cleared == [(str(mission.pk), u1.public_id)]


@pytest.mark.django_db
@ON
def test_leaves_departing_rows_and_departures_in_others_missions(users):
    u1, u2 = users
    mission = make_mission(u2, members=[u1])
    MissionMember.objects.filter(mission=mission, user=u1).update(
        state=MissionMember.State.DEPARTING, departure_reason=MissionMember.Reason.REMOVED
    )
    MissionDeparture.objects.create(
        mission=mission, user=u1, reason=MissionDeparture.Reason.REMOVED
    )
    assert reset(u1).status_code == 204
    assert not MissionMember.objects.filter(user=u1).exists()
    assert not MissionDeparture.objects.filter(user=u1).exists()
    assert Mission.objects.filter(pk=mission.pk).exists()


@pytest.mark.django_db
@ON
def test_clears_invites_and_requests(users):
    u1, u2 = users
    other = make_user("other@x.dev")
    mine = make_mission(u1)
    theirs = make_mission(u2, members=[u1])
    elsewhere = make_mission(other)
    MissionInvite.objects.create(mission=theirs, invited_user=other, invited_by=u1)
    MissionInvite.objects.create(mission=elsewhere, invited_user=u1, invited_by=other)
    MissionJoinRequest.objects.create(mission=elsewhere, user=u1)
    kept_invite = MissionInvite.objects.create(mission=elsewhere, invited_user=u2, invited_by=other)
    kept_request = MissionJoinRequest.objects.create(mission=elsewhere, user=u2)
    assert reset(u1).status_code == 204
    assert not MissionInvite.objects.filter(invited_user=u1).exists()
    assert not MissionInvite.objects.filter(invited_by=u1).exists()
    assert not MissionJoinRequest.objects.filter(user=u1).exists()
    assert MissionInvite.objects.filter(pk=kept_invite.pk).exists()
    assert MissionJoinRequest.objects.filter(pk=kept_request.pk).exists()
    assert not Mission.objects.filter(pk=mine.pk).exists()


@pytest.mark.django_db
@ON
def test_keeps_store_purchases(users):
    u1, u2 = users
    now = timezone.now()
    services.ensure_test_plan(u1)
    dev_pass = Subscription.objects.create(
        user=u1,
        kind=Subscription.Kind.OP_PASS,
        source=Subscription.Source.DEV,
        starts_at=now,
    )
    store = Subscription.objects.create(
        user=u1,
        source=Subscription.Source.APP_STORE,
        starts_at=now,
        expires_at=now + timedelta(days=30),
    )
    store_pass = Subscription.objects.create(
        user=u1,
        kind=Subscription.Kind.OP_PASS,
        source=Subscription.Source.PLAY_STORE,
        starts_at=now,
    )
    services.ensure_test_plan(u2)
    assert reset(u1).status_code == 204
    assert not Subscription.objects.filter(user=u1, source=Subscription.Source.DEV).exists()
    assert not Subscription.objects.filter(pk=dev_pass.pk).exists()
    assert Subscription.objects.filter(pk__in=[store.pk, store_pass.pk]).count() == 2
    # make_user's admin grant is not a test plan either.
    assert Subscription.objects.filter(user=u1, source=Subscription.Source.ADMIN).exists()
    assert Subscription.objects.filter(user=u2, source=Subscription.Source.DEV).exists()


def _crossed(u1, u2):
    make_mission(u1, members=[u2])
    make_mission(u2, members=[u1])


@pytest.mark.django_db
@ON
def test_either_order_no_error(users):
    u1, u2 = users
    _crossed(u1, u2)
    assert reset(u1).status_code == 204
    assert reset(u2).status_code == 204
    assert not Mission.objects.exists()
    _crossed(u1, u2)
    assert reset(u2).status_code == 204
    assert reset(u1).status_code == 204
    assert not Mission.objects.exists()
    assert not MissionMember.objects.exists()
    assert not MissionDeparture.objects.exists()


@pytest.mark.django_db
@ON
def test_agrees_to_current_terms_even_when_behind(users):
    u1, _ = users
    publish(LegalDocument.Kind.TERMS, date(2030, 1, 1))
    assert needs_terms(u1)
    assert reset(u1).status_code == 204
    assert not needs_terms(u1)


@pytest.mark.django_db
@ON
def test_idempotent(users):
    u1, u2 = users
    make_mission(u1, members=[u2])
    assert reset(u1).status_code == 204
    assert reset(u1).status_code == 204
