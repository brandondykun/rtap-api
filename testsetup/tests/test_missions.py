import pytest
from django.test import override_settings
from django.urls import reverse

from missions.models import Mission, MissionEvent, MissionMember
from missions.tests.conftest import client_for, make_user
from subscriptions import entitlements
from subscriptions.models import Subscription

URL = "test-setup-missions"
ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t2@x.dev"}))


def post(user, body):
    return client_for(user).post(reverse(URL), body, format="json")


@pytest.mark.django_db
@ON
def test_creates_mission_owned_by_caller():
    user = make_user("t2@x.dev", subscribed=False)
    resp = post(user, {"name": "Op Two"})
    assert resp.status_code == 201
    mission = Mission.objects.get(id=resp.json()["id"])
    assert mission.owner == user
    assert mission.name == "Op Two"
    members = MissionMember.objects.filter(mission=mission)
    assert members.count() == 1 and members.get().user == user
    assert resp.json()["join_code"] == mission.join_code
    assert not entitlements.is_running(mission)
    assert MissionEvent.objects.filter(mission=mission, action="created").count() == 1


@pytest.mark.django_db
@ON
def test_start_gives_test_plan_and_runs():
    user = make_user("t2@x.dev", subscribed=False)
    resp = post(user, {"name": "Op Two", "start": True})
    assert resp.status_code == 201
    mission = Mission.objects.get(id=resp.json()["id"])
    assert entitlements.is_running(mission)
    assert not mission.sync_only
    assert Subscription.objects.filter(user=user, source=Subscription.Source.DEV).count() == 1


@pytest.mark.django_db
@ON
def test_start_while_another_runs_is_409():
    user = make_user("t2@x.dev", subscribed=False)
    assert post(user, {"name": "One", "start": True}).status_code == 201
    resp = post(user, {"name": "Two", "start": True})
    assert resp.status_code == 409
    assert "other_mission_running" in resp.content.decode()


@pytest.mark.django_db
@ON
@pytest.mark.parametrize("body", [{"name": ""}, {}, {"name": "x" * 101}])
def test_name_required(body):
    user = make_user("t2@x.dev", subscribed=False)
    assert post(user, body).status_code == 400
