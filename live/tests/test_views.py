from datetime import UTC, datetime, timedelta

import fakeredis
import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.test import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from live import hooks, views
from live import store as store_module
from live.store import LiveStore
from missions.models import Mission, MissionMember
from missions.tests.conftest import client_for, make_mission, make_user
from subscriptions.models import Subscription

pytestmark = pytest.mark.django_db

T = 1_700_000_000_000


@pytest.fixture(autouse=True)
def live(monkeypatch):
    store = LiveStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(views, "get_store", lambda: store)
    monkeypatch.setattr(hooks, "get_store", lambda: store)
    monkeypatch.setattr(views, "_now_ms", lambda: T)
    with override_settings(LIVE_LOCATIONS_ENABLED=True):
        yield store


def body(at=T):
    return {"lat": 51.5, "lon": -0.1, "heading": 90.0, "accuracy": 5.0, "at": at}


def url(mission):
    return f"/api/v1/missions/{mission.id}/position/"


@pytest.fixture
def alice():
    return make_user("alice@example.com")


@pytest.fixture
def bob():
    return make_user("bob@example.com")


@pytest.fixture
def mission(alice, bob):
    return make_mission(alice, members=[bob])


def listen(mission):
    layer = get_channel_layer()
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(f"live.mission.{mission.id}", channel)
    return layer, channel


def test_post_position_broadcasts(mission, bob, live):
    layer, channel = listen(mission)
    response = client_for(bob).post(url(mission), body(), format="json")
    assert response.status_code == 204
    event = async_to_sync(layer.receive)(channel)
    assert event["publicId"] == bob.public_id
    assert event["message"]["type"] == "position"
    assert event["message"]["lat"] == 51.5
    assert live.snapshot(str(mission.id), T)[0].public_id == bob.public_id


def test_post_future_fix_clamped_to_server_now(mission, live):
    response = client_for(mission.owner).post(url(mission), body(at=T + 31_000), format="json")
    assert response.status_code == 204
    [stored] = live.snapshot(str(mission.id), T)
    assert stored.position.at == T


def test_post_invalid_400(mission, bob):
    bad = {**body(), "lat": 91}
    assert client_for(bob).post(url(mission), bad, format="json").status_code == 400
    no_heading = {k: v for k, v in body().items() if k != "heading"}
    assert client_for(bob).post(url(mission), no_heading, format="json").status_code == 400


def test_post_not_member_404(mission):
    stranger = make_user("eve@example.com")
    response = client_for(stranger).post(url(mission), body(), format="json")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_post_from_a_free_member(mission):
    free = make_user("free@example.com", subscribed=False)
    MissionMember.objects.create(mission=mission, user=free, state=MissionMember.State.ACTIVE)
    response = client_for(free).post(url(mission), body(), format="json")
    assert response.status_code == 204
    assert not Subscription.objects.filter(user=free).exists()


def test_post_to_a_mission_not_running_409(mission, bob):
    Mission.objects.filter(pk=mission.pk).update(ended_at=timezone.now())
    response = client_for(bob).post(url(mission), body(), format="json")
    assert response.status_code == 409
    assert response.json()["code"] == "mission_not_running"


def test_post_to_stopped_mission_wipes_lazily(mission, alice, bob, live):
    from live.store import Position

    live.put(
        str(mission.id),
        alice.public_id,
        "session-1",
        Position(
            lat=51.5, lon=-0.1, heading=90.0, accuracy=5.0, at=T, received_ms=T, source="live"
        ),
        T,
    )
    assert live.snapshot(str(mission.id), T)
    Mission.objects.filter(pk=mission.pk).update(runs_until=timezone.now() - timedelta(hours=1))
    response = client_for(bob).post(url(mission), body(), format="json")
    assert response.status_code == 409
    assert response.json()["code"] == "mission_not_running"
    assert live.snapshot(str(mission.id), T) == []


def test_post_rate_limited_429(mission, bob, monkeypatch):
    client = client_for(bob)
    assert client.post(url(mission), body(), format="json").status_code == 204
    monkeypatch.setattr(views, "_now_ms", lambda: T + 500)
    response = client.post(url(mission), body(at=T + 500), format="json")
    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"


def test_delete_clears_this_phone_everywhere(alice, bob, mission, live):
    other = make_mission(alice, members=[bob], name="Two")
    client = client_for(bob)
    assert client.post(url(mission), body(), format="json").status_code == 204
    assert client.post(url(other), body(), format="json").status_code == 204
    layer, channel = listen(mission)
    assert client.delete("/api/v1/live/position/").status_code == 204
    event = async_to_sync(layer.receive)(channel)
    assert event["message"] == {"type": "gone", "publicId": bob.public_id}
    assert live.snapshot(str(mission.id), T) == []
    assert live.snapshot(str(other.id), T) == []


def test_delete_needs_no_subscription(mission):
    nosub = make_user("sub@example.com", subscribed=False)
    assert client_for(nosub).delete("/api/v1/live/position/").status_code == 204


def test_delete_needs_auth(api_client):
    assert api_client.delete("/api/v1/live/position/").status_code == 401


def test_endpoints_503_when_off(mission, bob):
    client = client_for(bob)
    with override_settings(LIVE_LOCATIONS_ENABLED=False):
        post = client.post(url(mission), body(), format="json")
        delete = client.delete("/api/v1/live/position/")
    for response in (post, delete):
        assert response.status_code == 503
        assert response.json()["code"] == "live_unavailable"


def test_endpoints_503_without_redis(monkeypatch, mission, bob):
    """Switched on without REDIS_URL: unavailable, not a server error."""
    monkeypatch.setattr(views, "get_store", store_module.get_store)
    client = client_for(bob)
    with override_settings(REDIS_URL=None):
        post = client.post(url(mission), body(), format="json")
        delete = client.delete("/api/v1/live/position/")
    for response in (post, delete):
        assert response.status_code == 503
        assert response.json()["code"] == "live_unavailable"


def test_background_post_does_not_note_activity(mission, bob, monkeypatch):
    calls = []
    monkeypatch.setattr(views, "note_activity", lambda ids: calls.append(ids))
    client = client_for(bob)
    response = client.post(url(mission), {**body(), "source": "background"}, format="json")
    assert response.status_code == 204
    assert calls == []
    monkeypatch.setattr(views, "_now_ms", lambda: T + 2000)
    assert client.post(url(mission), body(at=T + 2000), format="json").status_code == 204
    assert len(calls) == 1


def test_background_post_stored_as_background(mission, bob, live):
    layer, channel = listen(mission)
    response = client_for(bob).post(url(mission), {**body(), "source": "background"}, format="json")
    assert response.status_code == 204
    event = async_to_sync(layer.receive)(channel)
    assert event["message"]["source"] == "background"
    assert live.snapshot(str(mission.id), T)[0].position.source == "background"


def test_post_bad_source_400(mission, bob):
    bad = {**body(), "source": "satellite"}
    assert client_for(bob).post(url(mission), bad, format="json").status_code == 400


STOPPED = datetime(2026, 12, 9, 10, 0, 0, 123456, tzinfo=UTC)
STOPPED_ISO = "2026-12-09T10:00:00.123456Z"


def stop_locations(mission):
    Mission.objects.filter(pk=mission.pk).update(location_stopped_at=STOPPED)


def test_post_ack_stop_ignored_until_a_stop(mission, bob, monkeypatch):
    client = client_for(bob)
    response = client.post(url(mission), {**body(), "ack_stop": None}, format="json")
    assert response.status_code == 204
    monkeypatch.setattr(views, "_now_ms", lambda: T + 2000)
    response = client.post(url(mission), {**body(T + 2000), "ack_stop": "abc"}, format="json")
    assert response.status_code == 204


def test_post_without_ack_refused_after_stop(mission, bob, live):
    stop_locations(mission)
    client = client_for(bob)
    for ack in (None, "abc", "2026-12-09T10:00:00.123455Z"):
        extra = {} if ack is None else {"ack_stop": ack}
        response = client.post(url(mission), {**body(), **extra}, format="json")
        assert response.status_code == 409, ack
        assert response.json()["code"] == "location_stopped"
        assert response.json()["data"] == {"stopped_at": STOPPED_ISO}
    assert live.snapshot(str(mission.id), T) == []
    response = client.post(url(mission), {**body(), "ack_stop": STOPPED_ISO}, format="json")
    assert response.status_code == 204
    assert [p.public_id for p in live.snapshot(str(mission.id), T)] == [bob.public_id]


@pytest.mark.parametrize(
    "ack", ["2026-12-09T10:00:00.123456+00:00", "2026-12-09 10:00:00.123456Z", "2026-12-10T00:00Z"]
)
def test_post_with_ack_at_or_after_stop_accepted(mission, bob, ack):
    stop_locations(mission)
    response = client_for(bob).post(url(mission), {**body(), "ack_stop": ack}, format="json")
    assert response.status_code == 204


def test_stop_committed_during_the_put_takes_the_position_back(mission, bob, live, monkeypatch):
    """The stop commits (and its wipe runs) between the check and the store write."""
    put = live.put

    def put_after_stop(*args):
        stop_locations(mission)
        return put(*args)

    monkeypatch.setattr(live, "put", put_after_stop)
    layer, channel = listen(mission)
    response = client_for(bob).post(url(mission), body(), format="json")
    assert response.status_code == 409
    assert response.json()["code"] == "location_stopped"
    assert response.json()["data"] == {"stopped_at": STOPPED_ISO}
    assert live.snapshot(str(mission.id), T) == []
    event = async_to_sync(layer.receive)(channel)
    assert event["message"] == {"type": "gone", "publicId": bob.public_id}


def test_ack_truncated_to_milliseconds_accepted(mission, alice, bob):
    """A JS client echoes the stop through a Date, which keeps whole milliseconds only."""
    response = client_for(alice).post(f"/api/v1/missions/{mission.id}/stop-locations/")
    stopped = parse_datetime(response.json()["location_stopped_at"])
    as_js = stopped.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + (
        f"{stopped.microsecond // 1000:03d}Z"
    )
    response = client_for(bob).post(url(mission), {**body(), "ack_stop": as_js}, format="json")
    assert response.status_code == 204


def test_delete_mission_position_clears_only_that_mission(alice, bob, mission, live):
    other = make_mission(alice, members=[bob], name="Two")
    client = client_for(bob)
    assert client.post(url(mission), body(), format="json").status_code == 204
    assert client.post(url(other), body(), format="json").status_code == 204
    layer_a, channel_a = listen(mission)
    layer_b, channel_b = listen(other)
    assert client.delete(url(mission)).status_code == 204
    event = async_to_sync(layer_a.receive)(channel_a)
    assert event["message"] == {"type": "gone", "publicId": bob.public_id}
    assert live.snapshot(str(mission.id), T) == []
    assert [p.public_id for p in live.snapshot(str(other.id), T)] == [bob.public_id]
    # nothing was broadcast to B
    assert channel_b not in layer_b.channels or layer_b.channels[channel_b].empty()


def test_delete_mission_position_not_member_404(mission):
    stranger = make_user("eve@example.com")
    response = client_for(stranger).delete(url(mission))
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_delete_mission_position_503_when_off(mission, bob):
    with override_settings(LIVE_LOCATIONS_ENABLED=False):
        response = client_for(bob).delete(url(mission))
    assert response.status_code == 503
    assert response.json()["code"] == "live_unavailable"


def behind(user):
    """Publish a newer Terms and Privacy pair, so the user (who agreed to the old one) is behind."""
    from datetime import date

    from accounts.tests.helpers import publish
    from core.models import LegalDocument

    publish(LegalDocument.Kind.TERMS, date(2030, 1, 1))
    publish(LegalDocument.Kind.PRIVACY, date(2030, 1, 1))
    return user


def test_a_behind_account_can_still_stop_sharing_everywhere(bob, mission, live):
    client = client_for(bob)
    assert client.post(url(mission), body(), format="json").status_code == 204
    behind(bob)
    assert client.delete("/api/v1/live/position/").status_code == 204
    assert live.snapshot(str(mission.id), T) == []


def test_a_behind_account_can_still_stop_sharing_in_a_mission(bob, mission, live):
    client = client_for(bob)
    assert client.post(url(mission), body(), format="json").status_code == 204
    behind(bob)
    assert client.delete(url(mission)).status_code == 204
    assert live.snapshot(str(mission.id), T) == []


def test_a_behind_account_cant_share_a_position(bob, mission):
    behind(bob)
    response = client_for(bob).post(url(mission), body(), format="json")
    assert response.status_code == 403
    assert response.json()["code"] == "terms_needed"
