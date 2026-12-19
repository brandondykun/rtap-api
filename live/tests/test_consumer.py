import asyncio
import threading
import uuid
from datetime import UTC, date, timedelta

import pytest
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.test import override_settings
from django.utils import timezone

from accounts.models import Session
from accounts.sessions import revoke, start_session
from accounts.terms import needs_terms
from accounts.tests.helpers import publish
from core.models import LegalDocument
from live import access, consumers
from live import store as store_module
from live.store import Position
from missions.models import MissionMember
from missions.sharing import host_cover_changed
from missions.tests.conftest import make_mission, make_user
from subscriptions.models import Subscription

from .conftest import T, open_phone

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.asyncio,
    pytest.mark.usefixtures("live_on", "store", "hang_up"),
]


def fix(at, lat=51.5):
    return {"type": "position", "lat": lat, "lon": -0.1, "heading": 90.0, "accuracy": 5.0, "at": at}


def shown(public_id, lat=51.5, age=0):
    return {
        "type": "position",
        "publicId": public_id,
        "lat": lat,
        "lon": -0.1,
        "heading": 90.0,
        "accuracy": 5.0,
        "ageMs": age,
        "source": "live",
    }


@database_sync_to_async
def token(user):
    return start_session(user).access


@database_sync_to_async
def session_for(user):
    pair = start_session(user)
    return pair.access, pair.session


@pytest.fixture
def alice(db):
    return make_user("alice@example.com")


@pytest.fixture
def bob(db):
    return make_user("bob@example.com")


@pytest.fixture
def carol(db):
    return make_user("carol@example.com")


@pytest.fixture
def mission(alice, bob):
    return make_mission(alice, members=[bob])


async def joined(mission, user_token, members=()):
    """A phone that has authenticated and received its snapshot."""
    phone = await open_phone(mission.id, user_token)
    assert await phone.receive() == {"type": "snapshot", "members": list(members)}
    return phone


# Closing


async def test_no_auth_within_10s_closes_4006(monkeypatch, mission):
    assert consumers.AUTH_TIMEOUT_S == 10
    monkeypatch.setattr(consumers, "AUTH_TIMEOUT_S", 0.05)
    phone = await open_phone(mission.id)
    assert await phone.closed() == (4006, "auth_timeout")


async def test_bad_token_4001(mission):
    phone = await open_phone(mission.id, "not-a-token")
    assert await phone.closed() == (4001, "token_invalid")


async def test_revoked_session_4002(mission, alice):
    access, session = await session_for(alice)
    await database_sync_to_async(revoke)(session, Session.RevokeReason.SIGN_OUT)
    phone = await open_phone(mission.id, access)
    assert await phone.closed() == (4002, "session_revoked")


async def test_not_member_4003(mission, carol):
    phone = await open_phone(mission.id, await token(carol))
    assert await phone.closed() == (4003, "not_a_member")


async def test_deleted_or_missing_mission_4003(mission, alice):
    mission.deleted_at = timezone.now()
    await database_sync_to_async(mission.save)()
    for mission_id in [mission.id, uuid.uuid4(), "not-a-uuid"]:
        phone = await open_phone(mission_id, await token(alice))
        assert await phone.closed() == (4003, "not_a_member")


@database_sync_to_async
def fall_behind(user):
    """Publish a newer pair, so the user hasn't agreed to the current one. Both kinds, because
    these transactional tests flush the seeded documents away."""
    publish(LegalDocument.Kind.TERMS, date(2099, 1, 1))
    publish(LegalDocument.Kind.PRIVACY, date(2099, 1, 1))
    assert needs_terms(user)


async def test_a_behind_account_is_closed_with_terms_needed(mission, alice):
    await fall_behind(alice)
    phone = await open_phone(mission.id, await token(alice))
    assert await phone.closed() == (4009, "terms_needed")


async def test_publishing_a_new_version_closes_an_open_connection_on_recheck(
    monkeypatch, mission, alice
):
    monkeypatch.setattr(consumers, "RECHECK_S", 0.05)
    phone = await joined(mission, await token(alice))
    await phone.nothing()
    await fall_behind(alice)
    assert await phone.closed() == (4009, "terms_needed")


async def test_falling_behind_takes_the_position_down_at_once(clock, store, mission, alice, bob):
    """Someone who hasn't agreed to the new version can't reach the app to stop sharing, so
    their last position goes as their connection closes, not 24 hours later."""
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(bob.public_id)
    await fall_behind(bob)
    await phone.send(fix(T + 1000))
    assert await phone.closed() == (4009, "terms_needed")
    assert await watcher.receive() == {"type": "gone", "publicId": bob.public_id}
    assert store.snapshot(str(mission.id), T) == []


async def test_the_app_hanging_up_while_behind_takes_the_position_down(
    clock, store, mission, alice, bob
):
    """The app learns it's behind from the API first and closes the socket itself."""
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(bob.public_id)
    await fall_behind(bob)
    await phone.disconnect()
    assert await watcher.receive() == {"type": "gone", "publicId": bob.public_id}
    assert store.snapshot(str(mission.id), T) == []


@pytest.fixture
def dave(db):
    return make_user("dave@example.com", subscribed=False)


async def test_a_free_member_shares(alice, dave):
    mission = await database_sync_to_async(make_mission)(alice, members=[dave])
    await joined(mission, await token(dave))


async def test_mission_not_running_4008(alice, dave):
    mission = await database_sync_to_async(make_mission)(alice, members=[dave], started=False)
    phone = await open_phone(mission.id, await token(dave))
    assert await phone.closed() == (4008, "mission_not_running")


async def test_setting_off_4005(mission, alice):
    with override_settings(LIVE_LOCATIONS_ENABLED=False):
        phone = await open_phone(mission.id)
        assert await phone.closed() == (4005, "live_unavailable")


async def test_no_redis_url_4005(monkeypatch, mission, alice):
    """Switched on without Redis: refuse as unavailable rather than fail into a 1011 loop."""
    monkeypatch.setattr(consumers, "get_store", store_module.get_store)
    with override_settings(REDIS_URL=None):
        phone = await open_phone(mission.id, await token(alice))
        assert await phone.closed() == (4005, "live_unavailable")


async def test_authenticate_finishing_after_disconnect_joins_nothing(monkeypatch, mission, alice):
    """The socket closed while access was being checked: no groups joined, no snapshot sent."""
    grant = await database_sync_to_async(access.check)(await token(alice), str(mission.id))
    consumer = consumers.LiveConsumer()
    consumer.scope = {"query_string": f"mission={mission.id}".encode()}
    consumer.grant = None
    consumer.closing = False
    consumer.left = False
    consumer.tasks = []
    consumer.mission_id = str(mission.id)
    consumer.channel_name = "test-channel"
    consumer.channel_layer = get_channel_layer()

    def check_then_disconnect(*args):
        consumer.closing = True  # disconnect() ran while the check was in its thread
        return grant

    joined_groups, sent = [], []

    async def group_add(group, channel):
        joined_groups.append(group)

    async def send_json(content, close=False):
        sent.append(content)

    monkeypatch.setattr(access, "check", check_then_disconnect)
    monkeypatch.setattr(consumer.channel_layer, "group_add", group_add)
    consumer.send_json = send_json
    try:
        await consumer._authenticate("token")
    finally:
        consumer._cancel_tasks()
    assert joined_groups == []
    assert sent == []
    assert consumer.grant is None


@pytest.mark.parametrize(
    "message",
    [
        {"type": "position", "lat": 51.5},
        {"type": "stop"},
        {"type": "nope"},
    ],
)
async def test_first_message_must_be_auth_4007(mission, message):
    phone = await open_phone(mission.id)
    await phone.send(message)
    assert await phone.closed() == (4007, "bad_message")


async def test_auth_without_token_string_4007(mission):
    phone = await open_phone(mission.id)
    await phone.send({"type": "auth", "token": 5})
    assert await phone.closed() == (4007, "bad_message")


async def test_second_auth_4007(mission, alice):
    phone = await joined(mission, await token(alice))
    await phone.send({"type": "auth", "token": await token(alice)})
    assert await phone.closed() == (4007, "bad_message")


async def test_binary_frame_4007(mission, alice):
    phone = await joined(mission, await token(alice))
    await phone.communicator.send_to(bytes_data=b"{}")
    assert await phone.closed() == (4007, "bad_message")


async def test_non_json_4007(mission, alice):
    phone = await joined(mission, await token(alice))
    await phone.communicator.send_to(text_data="{not json")
    assert await phone.closed() == (4007, "bad_message")


@pytest.mark.parametrize(
    "change",
    [
        {"lat": 90.5},
        {"lat": -91},
        {"lon": 180.5},
        {"lon": -181},
        {"heading": 360},
        {"heading": -1},
        {"accuracy": -0.1},
        {"lat": "51.5"},
        {"lat": True},
        {"lat": float("nan")},
        {"accuracy": None},
        {"at": 1.5},
        {"at": "now"},
        {"at": None},
        {"type": "teleport"},
    ],
)
async def test_invalid_position_4007(clock, mission, alice, change):
    phone = await joined(mission, await token(alice))
    await phone.send({**fix(T), **change})
    assert await phone.closed() == (4007, "bad_message")


async def test_position_missing_field_4007(clock, mission, alice):
    phone = await joined(mission, await token(alice))
    message = fix(T)
    del message["heading"]
    await phone.send(message)
    assert await phone.closed() == (4007, "bad_message")


async def test_future_at_clamped_to_server_now(clock, store, mission, alice, bob):
    """A fix more than 30 s ahead (a fast phone clock) is stored at the server's now."""
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T + 30_001))
    assert await watcher.receive() == shown(alice.public_id)
    [stored] = store.snapshot(str(mission.id), T)
    assert stored.position.at == T
    # The same fast clock keeps sharing: each clamped fix is newer than the last.
    clock.advance(1000)
    await phone.send(fix(clock.ms + 30_001, lat=52))
    assert await watcher.receive() == shown(alice.public_id, lat=52)
    # Up to 30 s ahead is kept as sent.
    clock.advance(1000)
    await phone.send(fix(clock.ms + 30_000, lat=53))
    assert await watcher.receive() == shown(alice.public_id, lat=53)
    [stored] = store.snapshot(str(mission.id), clock.ms)
    assert stored.position.at == clock.ms + 30_000


async def test_session_group_close_message_closes(mission, alice):
    access, session = await session_for(alice)
    phone = await joined(mission, access)
    await get_channel_layer().group_send(
        f"live.session.{session.id}",
        {"type": "live.close", "code": 4002, "reason": "session_revoked"},
    )
    assert await phone.closed() == (4002, "session_revoked")


# Positions


async def test_snapshot_on_join_excludes_self(clock, store, mission, alice, bob):
    store.put(str(mission.id), alice.public_id, "s-a", Position(1, 2, None, 3, T, T), T)
    bob_position = Position(51.5, -0.1, 90.0, 5.0, T - 4000, T - 2500)
    store.put(str(mission.id), bob.public_id, "s-b", bob_position, T - 2500)
    phone = await open_phone(mission.id, await token(alice))
    assert await phone.receive() == {
        "type": "snapshot",
        "members": [
            {
                "publicId": bob.public_id,
                "lat": 51.5,
                "lon": -0.1,
                "heading": 90.0,
                "accuracy": 5.0,
                "ageMs": 2500,
                "source": "live",
            }
        ],
    }


async def test_position_reaches_other_member_not_other_mission(clock, mission, alice, bob, carol):
    other = await database_sync_to_async(make_mission)(carol, members=[alice])
    outsider = await joined(other, await token(carol))
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send({**fix(T), "heading": None})
    assert await watcher.receive() == {**shown(alice.public_id), "heading": None}
    await outsider.nothing()
    await phone.nothing()


async def test_own_second_phone_not_sent_own_positions(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    second = await joined(mission, await token(alice))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    await second.nothing()


async def test_positions_faster_than_one_a_second_are_ignored(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    clock.advance(500)
    await phone.send(fix(clock.ms, lat=52))
    await watcher.nothing()
    clock.advance(500)
    await phone.send(fix(clock.ms, lat=53))
    assert await watcher.receive() == shown(alice.public_id, lat=53)


async def test_stop_sends_gone(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    await phone.send({"type": "stop"})
    assert await watcher.receive() == {"type": "gone", "publicId": alice.public_id}
    # The connection stays open: the stopped phone still sees teammates.
    await watcher.send(fix(T))
    assert await phone.receive() == shown(bob.public_id)


async def test_stop_hands_over_to_second_phone(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    first = await joined(mission, await token(alice))
    second = await joined(mission, await token(alice))
    await first.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    clock.advance(1000)
    await second.send(fix(clock.ms, lat=52))
    await watcher.nothing()
    clock.advance(1000)
    await first.send({"type": "stop"})
    assert await watcher.receive() == shown(alice.public_id, lat=52, age=1000)


async def test_disconnect_hands_over(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    first = await joined(mission, await token(alice))
    second = await joined(mission, await token(alice))
    await first.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    clock.advance(1000)
    await second.send(fix(clock.ms, lat=52))
    await watcher.nothing()
    await first.disconnect()
    assert await watcher.receive() == shown(alice.public_id, lat=52)
    # The last phone dropping keeps its position: teammates see it go silent, not vanish.
    await second.disconnect()
    await watcher.nothing()


async def test_disconnect_of_last_phone_keeps_position_until_expiry(
    monkeypatch, clock, store, mission, alice, bob
):
    monkeypatch.setattr(consumers, "SWEEP_S", 0.05)
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    await phone.disconnect()
    await watcher.nothing()
    # Sweeps keep it shown (silent after 60 s) ...
    clock.advance(61_000)
    await watcher.nothing()
    assert store.snapshot(str(mission.id), clock.ms)[0].public_id == alice.public_id
    # ... until its 24 hours run out.
    clock.advance(store_module.EXPIRE_MS - 61_000)
    assert await watcher.receive() == {"type": "gone", "publicId": alice.public_id}
    await watcher.nothing()


async def test_disconnect_hands_over_to_fresh_other_phone_at_once(clock, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    first = await joined(mission, await token(alice))
    second = await joined(mission, await token(alice))
    await second.send(fix(T, lat=52))
    assert await watcher.receive() == shown(alice.public_id, lat=52)
    clock.advance(30_000)
    await first.send(fix(clock.ms))
    await watcher.nothing()  # the second phone still holds
    clock.advance(1000)
    await second.disconnect()
    assert await watcher.receive() == shown(alice.public_id, age=1000)


async def test_bad_message_close_keeps_position(clock, store, mission, alice, bob):
    """Only an end of access deletes: a protocol error releases like a dropped connection."""
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    await phone.send({"type": "nope"})
    assert await phone.closed() == (4007, "bad_message")
    await watcher.nothing()
    assert store.snapshot(str(mission.id), T)[0].public_id == alice.public_id


async def test_sweep_handover_broadcast(monkeypatch, clock, mission, alice, bob):
    assert consumers.SWEEP_S == 10
    monkeypatch.setattr(consumers, "SWEEP_S", 0.05)
    watcher = await joined(mission, await token(bob))
    first = await joined(mission, await token(alice))
    second = await joined(mission, await token(alice))
    await first.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    clock.advance(30_000)
    await second.send(fix(clock.ms, lat=52))
    await watcher.nothing()
    # The first phone has been silent for 60 s: a sweep hands the marker to the second.
    clock.advance(30_000)
    assert await watcher.receive() == shown(alice.public_id, lat=52, age=30_000)
    await watcher.nothing()


# Re-checks


async def test_recheck_closes_when_the_host_lapses(monkeypatch, mission, alice, bob):
    assert consumers.RECHECK_S == 60
    monkeypatch.setattr(consumers, "RECHECK_S", 0.05)
    phone = await joined(mission, await token(bob))  # a member: the host's lapse stops them too
    await phone.nothing()
    await end_subscription(alice)
    assert await phone.closed() == (4008, "mission_not_running")


async def test_recheck_refusal_sends_gone(monkeypatch, clock, store, mission, alice, bob):
    monkeypatch.setattr(consumers, "RECHECK_S", 0.05)
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(bob.public_id)
    await drop_member(mission, bob)
    assert await phone.closed() == (4003, "not_a_member")
    assert await watcher.receive() == {"type": "gone", "publicId": bob.public_id}
    assert store.snapshot(str(mission.id), T) == []


async def test_position_rechecks_membership(clock, mission, bob):
    phone = await joined(mission, await token(bob))
    await database_sync_to_async(
        lambda: MissionMember.objects.filter(mission=mission, user=bob).update(
            state=MissionMember.State.DEPARTING
        )
    )()
    await phone.send(fix(T))
    assert await phone.closed() == (4003, "not_a_member")


async def test_position_rechecks_session(clock, mission, alice):
    access, session = await session_for(alice)
    phone = await joined(mission, access)
    await database_sync_to_async(revoke)(session, Session.RevokeReason.SIGN_OUT)
    await phone.send(fix(T))
    assert await phone.closed() == (4002, "session_revoked")


async def test_closed_phone_hands_over_its_position(clock, store, mission, alice, bob):
    watcher = await joined(mission, await token(bob))
    access, session = await session_for(alice)
    phone = await joined(mission, access)
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)
    await get_channel_layer().group_send(
        f"live.session.{session.id}",
        {"type": "live.close", "code": 4003, "reason": "not_a_member"},
    )
    assert await phone.closed() == (4003, "not_a_member")
    assert await watcher.receive() == {"type": "gone", "publicId": alice.public_id}
    # Closed by the server, the phone's position goes at once, before any disconnect.
    assert store.snapshot(str(mission.id), T) == []


async def drop_member(mission, user):
    """Make the user departing without the live hook, so only a re-check notices."""
    await database_sync_to_async(
        lambda: MissionMember.objects.filter(mission=mission, user=user).update(
            state=MissionMember.State.DEPARTING
        )
    )()


async def end_subscription(user):
    def end():
        Subscription.objects.filter(user=user).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        # A bulk update sends no signals: the host's missions stop as the admin's End now does.
        host_cover_changed(user.pk)

    await database_sync_to_async(end)()


async def test_recheck_refusal_racing_a_position_leaves_nothing(
    monkeypatch, clock, store, mission, alice, bob
):
    """The re-check closes the phone while its put is still running: the put must not stick."""
    monkeypatch.setattr(consumers, "RECHECK_S", 0.05)
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    entered, release = threading.Event(), threading.Event()
    put = store.put

    def gated_put(*args):
        entered.set()
        assert release.wait(2)
        return put(*args)

    monkeypatch.setattr(store, "put", gated_put)
    await phone.send(fix(T))
    assert await asyncio.to_thread(entered.wait, 1)
    await drop_member(mission, bob)
    assert await phone.closed() == (4003, "not_a_member")
    release.set()
    assert await watcher.receive() == {"type": "gone", "publicId": bob.public_id}
    await watcher.nothing()
    assert store.snapshot(str(mission.id), T) == []


async def test_store_error_closes_and_keeps_position(
    monkeypatch, clock, store, mission, alice, bob
):
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)

    def broken_put(*args):
        raise RuntimeError("redis down")

    monkeypatch.setattr(store, "put", broken_put)
    clock.advance(1000)
    await phone.send(fix(clock.ms))
    assert await phone.closed() == (1011, "internal_error")
    # A server fault isn't an end of access: the app reconnects, and meanwhile stays shown.
    await watcher.nothing()
    assert store.snapshot(str(mission.id), clock.ms)[0].public_id == alice.public_id


async def test_recheck_error_closes_and_keeps_position(
    monkeypatch, clock, store, mission, alice, bob
):
    watcher = await joined(mission, await token(bob))
    phone = await joined(mission, await token(alice))
    await phone.send(fix(T))
    assert await watcher.receive() == shown(alice.public_id)

    def broken_recheck(*args):
        raise RuntimeError("database down")

    monkeypatch.setattr(access, "recheck", broken_recheck)
    clock.advance(1000)
    await phone.send(fix(clock.ms))
    assert await phone.closed() == (1011, "internal_error")
    await watcher.nothing()
    assert store.snapshot(str(mission.id), clock.ms)[0].public_id == alice.public_id


async def test_socket_position_is_live(clock, store, mission, alice):
    """A socket position is stored as live, whatever the message says."""
    phone = await joined(mission, await token(alice))
    await phone.send({**fix(T), "source": "background"})
    await asyncio.sleep(0.2)
    [stored] = store.snapshot(str(mission.id), T)
    assert stored.position.source == "live"


async def test_socket_position_without_ack_after_stop(clock, store, mission, alice, bob):
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    stopped = timezone.now()
    await database_sync_to_async(
        lambda: type(mission).objects.filter(pk=mission.pk).update(location_stopped_at=stopped)
    )()
    at = stopped.astimezone(UTC).isoformat().replace("+00:00", "Z")
    await phone.send(fix(T))
    assert await phone.receive() == {"type": "location_stopped", "at": at}
    await watcher.nothing()
    assert store.snapshot(str(mission.id), T) == []
    await phone.send({**fix(T), "ackStop": at})
    assert await watcher.receive() == shown(bob.public_id)
    assert len(store.snapshot(str(mission.id), T)) == 1
    await phone.nothing()


async def test_stop_committed_during_the_put_takes_the_position_back(
    clock, store, mission, alice, bob, monkeypatch
):
    """The stop commits (and its wipe runs) between the position's check and the store write."""
    watcher = await joined(mission, await token(alice))
    phone = await joined(mission, await token(bob))
    stopped = timezone.now()
    put = store.put

    def put_after_stop(*args):
        type(mission).objects.filter(pk=mission.pk).update(location_stopped_at=stopped)
        return put(*args)

    monkeypatch.setattr(store, "put", put_after_stop)
    await phone.send(fix(T))
    at = stopped.astimezone(UTC).isoformat().replace("+00:00", "Z")
    assert await phone.receive() == {"type": "location_stopped", "at": at}
    assert await watcher.receive() == {"type": "gone", "publicId": bob.public_id}
    assert store.snapshot(str(mission.id), T) == []
    await phone.nothing()
