import json
import threading
import time

import fakeredis
import pytest
from django.test import override_settings

from live.store import (
    EXPIRE_MS,
    Gone,
    LiveStore,
    LiveUnavailable,
    Position,
    RateLimited,
    Shown,
    _client,
    _person_key,
    _phone_key,
    get_store,
)

T = 1_700_000_000_000
M = "mission-1"


def pos(received_ms, at=None, lat=51.5, source="live"):
    return Position(
        lat=lat,
        lon=-0.1,
        heading=None,
        accuracy=5.0,
        at=received_ms if at is None else at,
        received_ms=received_ms,
        source=source,
    )


@pytest.fixture
def store():
    return LiveStore(fakeredis.FakeRedis(decode_responses=True))


class Clock:
    """Redis's clock (fakeredis reads time.time), set to the ``now_ms`` the test passes."""

    def __init__(self, monkeypatch):
        self.ms = T
        monkeypatch.setattr(time, "time", lambda: self.ms / 1000)

    def __call__(self, ms):
        self.ms = ms
        return ms


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def test_first_phone_holds(store):
    a = pos(T)
    assert store.put(M, "p1", "A", a, now_ms=T) == Shown("p1", a)
    assert store.snapshot(M, now_ms=T) == [Shown("p1", a)]


def test_older_fix_from_the_same_source_is_dropped(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    assert store.put(M, "p1", "A", pos(T + 5000, at=T - 1000), now_ms=T + 5000) is None
    assert store.snapshot(M, now_ms=T + 5000) == [Shown("p1", a)]


def test_live_after_background_takes_over_with_an_older_fix(store):
    # Back in front, a still iPhone's map re-sends its last fix from before it went to the
    # background: older than the background one, but the map is open again, so it's shown live.
    store.put(M, "p1", "A", pos(T, source="background"), now_ms=T)
    live = pos(T + 5000, at=T - 60_000)
    assert store.put(M, "p1", "A", live, now_ms=T + 5000) == Shown("p1", live)
    assert store.snapshot(M, now_ms=T + 5000) == [Shown("p1", live)]


def test_second_phone_stored_not_shown(store):
    a, b = pos(T), pos(T + 1000, lat=52.0)
    store.put(M, "p1", "A", a, now_ms=T)
    assert store.put(M, "p1", "B", b, now_ms=T + 1000) is None
    assert store.snapshot(M, now_ms=T + 1000) == [Shown("p1", a)]
    # B's position was stored: it is what the marker moves to once A stops.
    assert store.stop(M, "p1", "A", now_ms=T + 2000) == Shown("p1", b)


def test_returning_phone_does_not_take_back(store):
    b = pos(T + 1000, lat=52.0)
    store.put(M, "p1", "A", pos(T), now_ms=T)
    store.put(M, "p1", "B", b, now_ms=T + 1000)
    store.stop(M, "p1", "A", now_ms=T + 2000)
    assert store.put(M, "p1", "A", pos(T + 3000), now_ms=T + 3000) is None
    assert store.snapshot(M, now_ms=T + 3000) == [Shown("p1", b)]


def test_stop_holder_hands_over_to_fresh_other(store):
    b = pos(T + 10_000, lat=52.0)
    store.put(M, "p1", "A", pos(T + 20_000), now_ms=T + 20_000)
    store.put(M, "p1", "B", b, now_ms=T + 10_000)
    assert store.stop(M, "p1", "A", now_ms=T + 30_000) == Shown("p1", b)
    assert store.snapshot(M, now_ms=T + 30_000) == [Shown("p1", b)]


def test_stop_holder_without_fresh_other_is_gone(store):
    store.put(M, "p1", "A", pos(T + 1000), now_ms=T + 1000)
    store.put(M, "p1", "B", pos(T), now_ms=T)  # B, last updated at T, goes silent
    assert store.stop(M, "p1", "A", now_ms=T + 60_000) == Gone("p1")
    assert store.snapshot(M, now_ms=T + 60_000) == []

    store.put(M, "p2", "C", pos(T), now_ms=T)
    assert store.stop(M, "p2", "C", now_ms=T + 1000) == Gone("p2")


def test_stop_non_holder_changes_nothing(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    store.put(M, "p1", "B", pos(T + 1000), now_ms=T + 1000)
    assert store.stop(M, "p1", "B", now_ms=T + 2000) is None
    assert store.snapshot(M, now_ms=T + 2000) == [Shown("p1", a)]
    # B's position is gone, so A stopping has nothing to hand over to.
    assert store.stop(M, "p1", "A", now_ms=T + 3000) == Gone("p1")


def test_release_holder_hands_over_to_fresh_other(store):
    b = pos(T + 10_000, lat=52.0)
    store.put(M, "p1", "A", pos(T + 20_000), now_ms=T + 20_000)
    store.put(M, "p1", "B", b, now_ms=T + 10_000)
    assert store.release(M, "p1", "A", now_ms=T + 30_000) == Shown("p1", b)
    assert store.snapshot(M, now_ms=T + 30_000) == [Shown("p1", b)]
    # The released phone is dropped, so it can't take the marker back.
    assert store.release(M, "p1", "A", now_ms=T + 31_000) is None
    assert store.stop(M, "p1", "B", now_ms=T + 32_000) == Gone("p1")


def test_release_last_phone_keeps_it_until_expiry(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    assert store.release(M, "p1", "A", now_ms=T + 1000) is None
    assert store.snapshot(M, now_ms=T + 1000) == [Shown("p1", a)]
    assert store.sweep(M, now_ms=T + 61_000) == []
    assert store.snapshot(M, now_ms=T + 61_000) == [Shown("p1", a)]
    assert store.sweep(M, now_ms=T + EXPIRE_MS) == [Gone("p1")]
    assert store.snapshot(M, now_ms=T + EXPIRE_MS) == []


def test_release_holder_without_fresh_other_keeps_holder(store):
    a = pos(T + 1000)
    store.put(M, "p1", "A", a, now_ms=T + 1000)
    store.put(M, "p1", "B", pos(T), now_ms=T)  # B goes silent
    assert store.release(M, "p1", "A", now_ms=T + 60_000) is None
    assert store.snapshot(M, now_ms=T + 60_000) == [Shown("p1", a)]


def test_release_non_holder_changes_nothing(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    store.put(M, "p1", "B", pos(T + 1000), now_ms=T + 1000)
    assert store.release(M, "p1", "B", now_ms=T + 2000) is None
    assert store.snapshot(M, now_ms=T + 2000) == [Shown("p1", a)]


def test_concurrent_releases_hand_over_once():
    server = fakeredis.FakeServer()
    first = LiveStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    second = LiveStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    b = pos(T + 1000, lat=52.0)
    first.put(M, "p1", "A", pos(T), now_ms=T)
    first.put(M, "p1", "B", b, now_ms=T + 1000)
    results = []
    barrier = threading.Barrier(2)

    def release(live_store):
        barrier.wait()
        results.append(live_store.release(M, "p1", "A", now_ms=T + 2000))

    threads = [threading.Thread(target=release, args=(s,)) for s in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results, key=repr) == sorted([Shown("p1", b), None], key=repr)


def test_silent_holder_hands_over_after_60s(store):
    b = pos(T + 30_000, lat=52.0)
    store.put(M, "p1", "A", pos(T), now_ms=T)
    store.put(M, "p1", "B", b, now_ms=T + 30_000)
    assert store.sweep(M, now_ms=T + 59_999) == []
    assert store.sweep(M, now_ms=T + 60_000) == [Shown("p1", b)]
    assert store.sweep(M, now_ms=T + 61_000) == []
    assert store.snapshot(M, now_ms=T + 61_000) == [Shown("p1", b)]


def test_silent_holder_without_fresh_other_stays_shown(store):
    a = pos(T + 1000)
    store.put(M, "p1", "A", a, now_ms=T + 1000)
    store.put(M, "p1", "B", pos(T), now_ms=T)
    assert store.sweep(M, now_ms=T + 300_000) == []
    assert store.snapshot(M, now_ms=T + 300_000) == [Shown("p1", a)]


def test_put_takes_over_from_silent_holder(store):
    b = pos(T + 60_000, lat=52.0)
    store.put(M, "p1", "A", pos(T), now_ms=T)
    assert store.put(M, "p1", "B", b, now_ms=T + 60_000) == Shown("p1", b)
    assert store.sweep(M, now_ms=T + 60_000) == []


DAY_MS = 24 * 60 * 60 * 1000


def test_a_silent_position_stays_shown_for_24_hours(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    assert store.sweep(M, now_ms=T + DAY_MS - 1) == []
    assert store.snapshot(M, now_ms=T + DAY_MS - 1) == [Shown("p1", a)]
    assert store.sweep(M, now_ms=T + DAY_MS) == [Gone("p1")]


def test_expired_position_is_gone_once(store):
    store.put(M, "p1", "A", pos(T), now_ms=T)
    assert store.sweep(M, now_ms=T + EXPIRE_MS - 1) == []
    assert store.snapshot(M, now_ms=T + EXPIRE_MS - 1) != []
    assert store.sweep(M, now_ms=T + EXPIRE_MS) == [Gone("p1")]
    assert store.sweep(M, now_ms=T + EXPIRE_MS + 1) == []
    assert store.snapshot(M, now_ms=T + EXPIRE_MS + 1) == []


def test_concurrent_sweeps_report_gone_once():
    server = fakeredis.FakeServer()
    LiveStore(fakeredis.FakeRedis(server=server, decode_responses=True)).put(
        M, "p1", "A", pos(T), now_ms=T
    )
    barrier = threading.Barrier(4)
    results = []

    def sweep():
        store = LiveStore(fakeredis.FakeRedis(server=server, decode_responses=True))
        barrier.wait()
        results.extend(store.sweep(M, now_ms=T + EXPIRE_MS))

    threads = [threading.Thread(target=sweep) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [Gone("p1")]


def test_rate_limit_one_per_second(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    with pytest.raises(RateLimited):
        store.put(M, "p1", "A", pos(T + 999, lat=52.0), now_ms=T + 999)
    assert store.snapshot(M, now_ms=T + 999) == [Shown("p1", a)]
    later = pos(T + 1000, lat=53.0)
    assert store.put(M, "p1", "A", later, now_ms=T + 1000) == Shown("p1", later)


def test_older_at_ignored(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    assert store.put(M, "p1", "A", pos(T + 2000, at=T - 5000), now_ms=T + 2000) is None
    assert store.snapshot(M, now_ms=T + 2000) == [Shown("p1", a)]


def test_two_phones_put_at_once_one_holder():
    server = fakeredis.FakeServer()
    for round_ in range(20):
        public_id = f"p{round_}"
        barrier = threading.Barrier(2)
        results = []

        def put(session_id, public_id=public_id, barrier=barrier, results=results):
            store = LiveStore(fakeredis.FakeRedis(server=server, decode_responses=True))
            barrier.wait()
            results.append(store.put(M, public_id, session_id, pos(T), now_ms=T))

        threads = [threading.Thread(target=put, args=(s,)) for s in ("A", "B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(results, key=lambda r: r is None) == [Shown(public_id, pos(T)), None]


def test_clear_session_spans_missions(store):
    b2 = pos(T + 1000, lat=52.0)
    store.put("m1", "p1", "S", pos(T), now_ms=T)
    store.put("m2", "p1", "S", pos(T), now_ms=T)
    store.put("m2", "p1", "B", b2, now_ms=T + 1000)
    store.put("m3", "p1", "C", pos(T), now_ms=T)
    store.put("m3", "p1", "S", pos(T + 1000), now_ms=T + 1000)

    changes = store.clear_session("S", now_ms=T + 2000)

    assert sorted(changes, key=lambda c: c[0]) == [("m1", Gone("p1")), ("m2", Shown("p1", b2))]
    assert store.snapshot("m1", now_ms=T + 2000) == []
    assert store.snapshot("m2", now_ms=T + 2000) == [Shown("p1", b2)]
    assert store.snapshot("m3", now_ms=T + 2000) == [Shown("p1", pos(T))]
    assert store.clear_session("S", now_ms=T + 3000) == []
    # S's position in m3 was deleted too: C stopping has nothing to hand over to.
    assert store.stop("m3", "p1", "C", now_ms=T + 3000) == Gone("p1")


def test_clear_member(store):
    c = pos(T)
    store.put(M, "p1", "A", pos(T), now_ms=T)
    store.put(M, "p1", "B", pos(T + 1000), now_ms=T + 1000)
    store.put(M, "p2", "C", c, now_ms=T)
    assert store.clear_member(M, "p1") == Gone("p1")
    assert store.snapshot(M, now_ms=T + 2000) == [Shown("p2", c)]
    assert store.clear_member(M, "p1") is None
    assert store.clear_session("A", now_ms=T + 2000) == []
    assert store.sweep(M, now_ms=T + EXPIRE_MS) == [Gone("p2")]


def test_clear_mission(store):
    store.put(M, "p1", "A", pos(T), now_ms=T)
    store.put(M, "p2", "B", pos(T), now_ms=T)
    store.put("other", "p1", "A", pos(T), now_ms=T)
    store.clear_mission(M)
    assert store.snapshot(M, now_ms=T) == []
    assert store.sweep(M, now_ms=T + EXPIRE_MS) == []
    assert store.clear_session("A", now_ms=T) == [("other", Gone("p1"))]


def test_snapshot_lists_holders_only(store):
    a, c = pos(T), pos(T, lat=40.0)
    store.put(M, "p1", "A", a, now_ms=T)
    store.put(M, "p1", "B", pos(T + 1000, lat=52.0), now_ms=T + 1000)
    store.put(M, "p2", "C", c, now_ms=T)
    snapshot = store.snapshot(M, now_ms=T + 1000)
    assert sorted(snapshot, key=lambda s: s.public_id) == [Shown("p1", a), Shown("p2", c)]


def test_non_update_writes_do_not_extend_retention(store, clock):
    redis = store.client
    store.put(M, "p1", "A", pos(T), now_ms=clock(T))
    store.put(M, "p1", "B", pos(T + 1000), now_ms=clock(T + 1000))
    store.put(M, "p1", "C", pos(T + 2000), now_ms=clock(T + 2000))
    assert store.stop(M, "p1", "C", now_ms=clock(T + 800_000)) is None
    assert redis.pttl(_phone_key(M, "p1", "A")) == EXPIRE_MS - 800_000
    assert redis.pttl(_phone_key(M, "p1", "B")) == EXPIRE_MS - 799_000
    # The hash holds no position; it outlives the newest phone by the 60 s grace only.
    assert redis.pttl(_person_key(M, "p1")) == EXPIRE_MS - 799_000 + 60_000


def test_sweep_handover_does_not_extend_retention(store, clock):
    redis = store.client
    b = pos(T + 30_000, lat=52.0)
    store.put(M, "p1", "A", pos(T), now_ms=clock(T))
    store.put(M, "p1", "B", b, now_ms=clock(T + 30_000))
    assert store.sweep(M, now_ms=clock(T + 60_000)) == [Shown("p1", b)]
    assert redis.pttl(_phone_key(M, "p1", "A")) == EXPIRE_MS - 60_000
    assert redis.pttl(_phone_key(M, "p1", "B")) == EXPIRE_MS - 30_000
    assert redis.pttl(_person_key(M, "p1")) == EXPIRE_MS - 30_000 + 60_000


def test_older_phone_gone_from_redis_at_expiry_while_other_updates(store, clock):
    redis = store.client

    def stored_values():
        values = []
        for key in redis.keys():
            if redis.type(key) == "string":
                values.append(redis.get(key))
            elif redis.type(key) == "hash":
                values.extend(redis.hvals(key))
        return values

    store.put(M, "p1", "A", pos(T, lat=11.11), now_ms=clock(T))
    for ms in range(T + 1000, T + EXPIRE_MS, EXPIRE_MS // 9):
        store.put(M, "p1", "B", pos(ms), now_ms=clock(ms))
    assert any("11.11" in value for value in stored_values())
    clock(T + EXPIRE_MS + 1)  # A's time is up; nothing has written since B's last update
    assert not any("11.11" in value for value in stored_values())
    store.put(M, "p1", "B", pos(T + EXPIRE_MS + 1000), now_ms=clock(T + EXPIRE_MS + 1000))
    assert not any("11.11" in value for value in stored_values())


def test_expired_holder_without_fresh_other_is_gone(store):
    a = pos(T)
    store.put(M, "p1", "A", a, now_ms=T)
    store.put(M, "p1", "B", pos(T + 30_000), now_ms=T + 30_000)
    # No sweep runs until A expires; B, updated 30 s after A, is stored but not fresh.
    assert store.snapshot(M, now_ms=T + EXPIRE_MS - 1) == [Shown("p1", a)]
    assert store.snapshot(M, now_ms=T + EXPIRE_MS) == []
    assert store.sweep(M, now_ms=T + EXPIRE_MS) == [Gone("p1")]
    assert store.sweep(M, now_ms=T + EXPIRE_MS + 1) == []


def test_snapshot_matches_sweep_for_silent_holder(store):
    b = pos(T + 30_000, lat=52.0)
    store.put(M, "p1", "A", pos(T), now_ms=T)
    store.put(M, "p1", "B", b, now_ms=T + 30_000)
    # No sweep has run yet; the snapshot already shows what the sweep will.
    assert store.snapshot(M, now_ms=T + 60_000) == [Shown("p1", b)]
    assert store.sweep(M, now_ms=T + 60_000) == [Shown("p1", b)]


def test_phone_returning_after_expiry_is_stored(store):
    store.put(M, "p1", "A", pos(T), now_ms=T)
    later = pos(T + EXPIRE_MS)
    assert store.put(M, "p1", "A", later, now_ms=T + EXPIRE_MS) == Shown("p1", later)
    assert store.snapshot(M, now_ms=T + EXPIRE_MS) == [Shown("p1", later)]


@override_settings(REDIS_URL="redis://localhost:6379/0")
def test_get_store_builds_from_redis_url():
    assert isinstance(get_store(), LiveStore)


@override_settings(REDIS_URL=None)
def test_get_store_needs_redis_url():
    with pytest.raises(LiveUnavailable, match="REDIS_URL"):
        get_store()


def test_client_has_socket_timeouts():
    """A Redis that stops answering fails a call within seconds instead of hanging it."""
    kwargs = _client("redis://localhost:6379/9").connection_pool.connection_kwargs
    assert kwargs["socket_connect_timeout"] == 2
    assert kwargs["socket_timeout"] == 2


def test_store_keeps_source(store):
    background = Position(1, 2, None, 3, T, T, source="background")
    store.put(M, "alice", "s1", background, T)
    [shown] = store.snapshot(M, T)
    assert shown.position.source == "background"


def test_stored_json_without_source_loads_live(store):
    store.put(M, "alice", "s1", pos(T), T)
    key = _phone_key(M, "alice", "s1")
    data = json.loads(store.client.get(key))
    del data["source"]
    store.client.set(key, json.dumps(data))
    [shown] = store.snapshot(M, T)
    assert shown.position.source == "live"
