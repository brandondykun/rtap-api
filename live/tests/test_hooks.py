import uuid
from datetime import UTC

import pytest
from channels.db import database_sync_to_async
from django.db import transaction
from django.test import override_settings

from accounts import lifecycle as account_lifecycle
from accounts.models import Session
from accounts.sessions import revoke, revoke_all, start_session
from live import hooks
from live.store import Position
from missions import lifecycle
from missions import sharing as mission_sharing
from missions.models import MissionMember
from missions.tests.conftest import make_mission, make_user

from .conftest import T, open_phone

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.asyncio,
    pytest.mark.usefixtures("live_on", "store", "hang_up", "clock"),
]


def fix(at=T):
    return {
        "type": "position",
        "lat": 51.5,
        "lon": -0.1,
        "heading": 90.0,
        "accuracy": 5.0,
        "at": at,
    }


@database_sync_to_async
def pair(user):
    result = start_session(user)
    return result.access, result.session


@pytest.fixture
def alice(db):
    return make_user("alice@example.com")


@pytest.fixture
def bob(db):
    return make_user("bob@example.com")


@pytest.fixture
def mission(alice, bob):
    return make_mission(alice, members=[bob])


async def joined(mission, access):
    phone = await open_phone(mission.id, access)
    assert (await phone.receive())["type"] == "snapshot"
    return phone


async def sharing(mission, user):
    """A phone of `user` that has joined and sent a position; returns (phone, session)."""
    access, session = await pair(user)
    phone = await joined(mission, access)
    await phone.send(fix())
    return phone, session


def gone(user):
    return {"type": "gone", "publicId": user.public_id}


async def test_leave_clears_and_closes(mission, alice, bob, store):
    watcher = await joined(mission, (await pair(alice))[0])
    phone, _ = await sharing(mission, bob)
    assert (await watcher.receive())["publicId"] == bob.public_id
    await database_sync_to_async(lifecycle.leave_mission)(
        mission, bob, token=uuid.uuid4(), keep_copy=True
    )
    assert await watcher.receive() == gone(bob)
    assert await phone.closed() == (4003, "not_a_member")
    await watcher.nothing()
    assert store.snapshot(str(mission.id), T) == []


@pytest.mark.parametrize("force", [False, True])
async def test_remove_clears_and_closes(mission, alice, bob, force):
    watcher = await joined(mission, (await pair(alice))[0])
    phone, _ = await sharing(mission, bob)
    assert (await watcher.receive())["publicId"] == bob.public_id
    member = await database_sync_to_async(MissionMember.objects.get)(mission=mission, user=bob)
    await database_sync_to_async(lifecycle.remove_member)(mission, member, force=force)
    assert await watcher.receive() == gone(bob)
    assert await phone.closed() == (4003, "not_a_member")


async def test_removal_leaves_the_persons_phone_on_another_mission(mission, alice, bob):
    other = await database_sync_to_async(make_mission)(alice, members=[bob])
    elsewhere = await joined(other, (await pair(bob))[0])
    phone, _ = await sharing(mission, bob)
    member = await database_sync_to_async(MissionMember.objects.get)(mission=mission, user=bob)
    await database_sync_to_async(lifecycle.remove_member)(mission, member, force=False)
    assert await phone.closed() == (4003, "not_a_member")
    await elsewhere.nothing()


async def test_delete_mission_clears_everyone(mission, alice, bob, store):
    owner_phone = await joined(mission, (await pair(alice))[0])
    member_phone, _ = await sharing(mission, bob)
    assert (await owner_phone.receive())["publicId"] == bob.public_id
    await database_sync_to_async(lifecycle.delete_mission)(mission)
    assert await owner_phone.closed() == (4003, "not_a_member")
    assert await member_phone.closed() == (4003, "not_a_member")
    assert store.snapshot(str(mission.id), T) == []


async def test_delete_mission_with_no_other_members_clears_it(alice, store):
    solo = await database_sync_to_async(make_mission)(alice)
    phone = await joined(solo, (await pair(alice))[0])
    store.put(str(solo.id), alice.public_id, "s1", Position(1, 2, None, 3, T, T), T)
    await database_sync_to_async(lifecycle.delete_mission)(solo)
    assert await phone.closed() == (4003, "not_a_member")
    assert store.snapshot(str(solo.id), T) == []


async def test_sign_out_clears_that_phone_only(mission, alice, bob, store):
    watcher = await joined(mission, (await pair(bob))[0])
    phone, session = await sharing(mission, alice)
    other_phone, _ = await sharing(mission, alice)
    assert (await watcher.receive())["publicId"] == alice.public_id
    await database_sync_to_async(revoke)(session, Session.RevokeReason.SIGN_OUT)
    assert await phone.closed() == (4002, "session_revoked")
    # The other phone takes over the marker or it is shown again; either way it stays open.
    await other_phone.nothing()
    shown = store.snapshot(str(mission.id), T)
    assert [change.public_id for change in shown] == [alice.public_id]


async def test_sign_out_of_only_phone_sends_gone(mission, alice, bob):
    watcher = await joined(mission, (await pair(bob))[0])
    phone, session = await sharing(mission, alice)
    await watcher.receive()
    await database_sync_to_async(revoke)(session, Session.RevokeReason.SIGN_OUT)
    assert await watcher.receive() == gone(alice)
    assert await phone.closed() == (4002, "session_revoked")


async def test_password_change_clears_other_phones(mission, alice, bob):
    watcher = await joined(mission, (await pair(bob))[0])
    keep_access, keep = await pair(alice)
    kept = await joined(mission, keep_access)
    other, _ = await sharing(mission, alice)
    assert (await watcher.receive())["publicId"] == alice.public_id
    await database_sync_to_async(revoke_all)(
        alice, Session.RevokeReason.PASSWORD_CHANGE, except_session=keep
    )
    assert await other.closed() == (4002, "session_revoked")
    await kept.nothing()
    assert await watcher.receive() == gone(alice)


async def test_deletion_requested_clears_all_phones(mission, alice, bob, monkeypatch):
    monkeypatch.setattr("accounts.emails.send_deletion_scheduled", lambda user: None)
    watcher = await joined(mission, (await pair(bob))[0])
    first, _ = await sharing(mission, alice)
    second, _ = await sharing(mission, alice)
    await watcher.receive()
    await database_sync_to_async(account_lifecycle.schedule_deletion)(alice)
    assert await first.closed() == (4002, "session_revoked")
    assert await second.closed() == (4002, "session_revoked")
    assert await watcher.receive() == gone(alice)


async def test_rolled_back_transaction_clears_nothing(mission, alice, bob, store):
    watcher = await joined(mission, (await pair(bob))[0])
    phone, session = await sharing(mission, alice)
    await watcher.receive()

    def attempt():
        with pytest.raises(RuntimeError), transaction.atomic():
            lifecycle.delete_mission(mission)
            revoke(session, Session.RevokeReason.SIGN_OUT)
            raise RuntimeError

    await database_sync_to_async(attempt)()
    await watcher.nothing()
    await phone.nothing()
    assert len(store.snapshot(str(mission.id), T)) == 1


async def test_hooks_do_nothing_when_off(mission, alice, bob, store):
    store.put(str(mission.id), alice.public_id, "s1", Position(1, 2, None, 3, T, T), T)
    with override_settings(LIVE_LOCATIONS_ENABLED=False):
        await database_sync_to_async(lifecycle.delete_mission)(mission)
    assert len(store.snapshot(str(mission.id), T)) == 1


async def test_store_failure_does_not_break_the_operation(mission, alice, bob, monkeypatch, caplog):
    def broken():
        raise ConnectionError("redis down")

    monkeypatch.setattr(hooks, "get_store", broken)
    await database_sync_to_async(lifecycle.leave_mission)(
        mission, bob, token=uuid.uuid4(), keep_copy=True
    )
    assert not await database_sync_to_async(
        MissionMember.objects.filter(mission=mission, user=bob).exists
    )()
    assert "Live location clean-up failed" in caplog.text


async def test_purged_member_is_cleared_and_closed(mission, alice, bob, store):
    watcher = await joined(mission, (await pair(alice))[0])
    phone, _ = await sharing(mission, bob)
    assert (await watcher.receive())["publicId"] == bob.public_id
    assert await database_sync_to_async(account_lifecycle.purge)(bob)
    assert await watcher.receive() == gone(bob)
    assert await phone.closed() in [(4003, "not_a_member"), (4002, "session_revoked")]
    assert store.snapshot(str(mission.id), T) == []


async def test_stop_locations_wipes_positions_and_tells_phones(alice, bob, store):
    carol = await database_sync_to_async(make_user)("carol@example.com")
    mission = await database_sync_to_async(make_mission)(alice, members=[bob, carol])
    mission_id = str(mission.id)
    store.put(mission_id, bob.public_id, "s-bob", Position(1, 2, None, 3, T, T), T)
    store.put(mission_id, carol.public_id, "s-carol", Position(4, 5, None, 6, T, T), T)
    watcher = await joined(mission, (await pair(alice))[0])
    bob_phone = await joined(mission, (await pair(bob))[0])

    stopped = await database_sync_to_async(mission_sharing.stop_locations)(alice, mission.id)

    at = stopped.location_stopped_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    told = {"type": "location_stopped", "at": at}
    assert [await watcher.receive() for _ in range(3)] in (
        [gone(bob), gone(carol), told],
        [gone(carol), gone(bob), told],
    )
    # A phone never hears about its own person.
    assert [await bob_phone.receive() for _ in range(2)] == [gone(carol), told]
    assert store.snapshot(mission_id, T) == []
    # Both stay connected.
    await watcher.nothing()
    await bob_phone.nothing()


async def test_stop_locations_with_nobody_sharing_still_tells_phones(mission, alice, store):
    watcher = await joined(mission, (await pair(alice))[0])
    stopped = await database_sync_to_async(mission_sharing.stop_locations)(alice, mission.id)
    at = stopped.location_stopped_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    assert await watcher.receive() == {"type": "location_stopped", "at": at}
    await watcher.nothing()
