import fakeredis
import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.test import override_settings
from django.utils import timezone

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
