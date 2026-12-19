import time
import uuid

import fakeredis
import pytest
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from live.store import LiveStore, Position
from missions.tests.conftest import client_for, make_mission, make_user
from testsetup import views

URL = "test-setup-positions"
ON = override_settings(
    TEST_SETUP_ENABLED=True,
    TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev", "t2@x.dev"}),
    LIVE_LOCATIONS_ENABLED=True,
)


@pytest.fixture
def store(monkeypatch):
    live_store = LiveStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(views, "get_store", lambda: live_store)
    return live_store


def get(user, mission_id):
    return client_for(user).get(reverse(URL, args=[mission_id]))


def now_ms():
    return int(time.time() * 1000)


@pytest.mark.django_db
@ON
def test_lists_shown_members(store):
    host = make_user("t2@x.dev")
    member = make_user("t1@x.dev")
    mission = make_mission(host, members=[member])
    t = now_ms()
    store.put(str(mission.id), member.public_id, "s1", Position(1, 2, None, 3, t, t), t)
    res = get(host, mission.id)
    assert res.status_code == 200
    assert res.json() == [{"public_id": member.public_id, "source": "live", "at": t}]


@pytest.mark.django_db
@ON
def test_empty_after_stop(store):
    host = make_user("t2@x.dev")
    member = make_user("t1@x.dev")
    mission = make_mission(host, members=[member])
    t = now_ms()
    store.put(str(mission.id), member.public_id, "s1", Position(1, 2, None, 3, t, t), t)
    store.stop(str(mission.id), member.public_id, "s1", now_ms())
    assert get(host, mission.id).json() == []


@pytest.mark.django_db
@ON
def test_positions_not_member_404(store):
    host = make_user("t2@x.dev")
    outsider = make_user("t1@x.dev")
    mission = make_mission(host)
    assert get(outsider, mission.id).status_code == 404


@pytest.mark.django_db
@ON
def test_unknown_mission_404(store):
    assert get(make_user("t1@x.dev"), uuid.uuid4()).status_code == 404


@override_settings(TEST_SETUP_ENABLED=False, TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev"}))
def test_positions_off_404():
    assert APIClient().get(reverse(URL, args=[uuid.uuid4()])).status_code == 404


@pytest.mark.django_db
@ON
def test_positions_caller_not_listed_404(store):
    other = make_user("other@x.dev")
    mission = make_mission(other)
    assert get(other, mission.id).status_code == 404
