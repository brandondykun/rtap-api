from datetime import timedelta
from unittest import mock

import fakeredis
import pytest
from django.utils import timezone

from accounts.models import Session
from accounts.sessions import start_session
from core.site_settings import get_site_settings
from live.store import LiveStore, Position
from missions import admin_activity
from missions.admin_activity import (
    activity_dashboard,
    devices_active_since,
    devices_online,
    scaling_warning,
    sharing_locations_now,
)
from missions.tests.conftest import make_mission, make_user

pytestmark = pytest.mark.django_db


def refreshed(user, ago, revoked=False):
    start_session(user)
    session = Session.objects.filter(user=user).latest("created_at")
    session.last_refreshed_at = timezone.now() - ago
    session.revoked_at = timezone.now() if revoked else None
    session.save()


def test_devices_online_counts_open_apps_only():
    a, b, c, d = (make_user(f"{n}@example.com") for n in "abcd")
    refreshed(a, timedelta(minutes=5))
    refreshed(b, timedelta(minutes=19))
    refreshed(c, timedelta(minutes=30))  # closed a while ago
    refreshed(d, timedelta(minutes=2), revoked=True)  # signed out
    now = timezone.now()
    assert devices_online(now) == 2
    assert devices_active_since(now - timedelta(hours=24)) == 4


def test_scaling_warning_at_the_setting_and_off_at_zero():
    assert scaling_warning(99, 100) is None
    assert "PowerSync Cloud's usage page" in scaling_warning(100, 100)
    assert scaling_warning(5_000, 0) is None


def test_running_missions_and_their_players():
    host, member = make_user("host@example.com"), make_user("member@example.com")
    make_mission(host, members=[member])
    make_mission(make_user("idle@example.com"), started=False)
    cards = {c["title"]: c for c in activity_dashboard()["activity_cards"]}
    assert cards["Missions running now"]["value"] == "1"
    assert cards["Missions running now"]["help"] == "2 players in them"


def test_sharing_locations_counts_fresh_positions_in_running_missions():
    host = make_user("host@example.com")
    mission = make_mission(host)
    store = LiveStore(fakeredis.FakeRedis(decode_responses=True))
    now = timezone.now()
    now_ms = int(now.timestamp() * 1000)

    def put(public_id, session, received_ms):
        pos = Position(
            lat=1, lon=2, heading=None, accuracy=5, at=received_ms, received_ms=received_ms
        )
        store.put(str(mission.id), public_id, session, pos, now_ms=received_ms)

    put("P1", "s1", now_ms - 10_000)
    put("P2", "s2", now_ms - 5 * 60_000)  # silent: dimmed on the map, not sharing now
    with mock.patch.object(admin_activity, "get_store", return_value=store):
        assert sharing_locations_now([mission.id], now) == 1


def test_sharing_locations_unknown_without_redis(settings):
    settings.REDIS_URL = ""
    assert sharing_locations_now([], timezone.now()) is None


def test_dashboard_warns_when_devices_online_reach_the_setting():
    site = get_site_settings()
    site.scaling_check_devices = 1
    site.save()
    refreshed(make_user("a@example.com"), timedelta(minutes=1))
    online = activity_dashboard()["activity_cards"][0]
    assert online["title"] == "Devices online now"
    assert online["warning"] is not None
