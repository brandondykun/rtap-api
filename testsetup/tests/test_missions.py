import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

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


def get(user):
    return client_for(user).get(reverse(URL))


@pytest.mark.django_db
@ON
def test_lists_the_callers_missions_on_the_server():
    """What a flow checks to see which missions reached the server: the caller's own, not deleted,
    with whether each runs. Other people's missions aren't listed."""
    user = make_user("t2@x.dev", subscribed=False)
    other = make_user("t9@x.dev", subscribed=False)
    post(user, {"name": "Bravo"})
    alpha = post(user, {"name": "Alpha", "start": True}).json()["id"]
    gone = post(user, {"name": "Gone"}).json()["id"]
    Mission.objects.filter(id=gone).update(deleted_at=timezone.now())
    client_for(other).post(reverse(URL), {"name": "Not mine"}, format="json")

    resp = get(user)
    assert resp.status_code == 200
    assert resp.json() == [
        {"id": alpha, "name": "Alpha", "running": True},
        {"id": resp.json()[1]["id"], "name": "Bravo", "running": False},
    ]


@pytest.mark.django_db
@ON
def test_lists_nothing_for_a_caller_with_no_missions():
    assert get(make_user("t2@x.dev", subscribed=False)).json() == []
