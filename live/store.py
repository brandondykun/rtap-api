"""Live positions in Redis, one marker per person.

Each person in a mission has one hash, ``live:{mission}:person:{public_id}``, with a
``pos:{session}`` field per phone (its last position, as JSON) and a ``holder`` field naming the
phone whose position teammates see. Every change to a person runs as a WATCH/MULTI transaction on
that one key, so two phones putting at once can't both become holder and only the caller whose
transaction made a change reports it. (A Lua script would do the same, but fakeredis can't run Lua
without the lupa package.)

Two sets index the hashes: ``live:{mission}:people`` (people with a hash in that mission) and
``live:session:{session}`` (the missions and people a phone shared as). Both may point at hashes
that are already gone; readers skip those.

Expiry and silence are decided from each position's ``received_ms`` against the caller's ``now_ms``.
Redis TTLs only clean up keys nobody swept, so they run a minute past the 15-minute expiry: the
sweep reports ``Gone`` first.
"""

import json
from dataclasses import asdict, dataclass
from functools import cache

import redis
from django.conf import settings

EXPIRE_MS = 900_000
SILENT_MS = 60_000
MIN_INTERVAL_MS = 1000
KEY_TTL_MS = EXPIRE_MS + 60_000

HOLDER = "holder"
POS = "pos:"


class RateLimited(Exception):
    """The phone sent its previous position under a second ago; nothing was stored."""


@dataclass(frozen=True)
class Position:
    lat: float
    lon: float
    heading: float | None
    accuracy: float
    at: int
    received_ms: int


@dataclass(frozen=True)
class Shown:
    public_id: str
    position: Position


@dataclass(frozen=True)
class Gone:
    public_id: str


Change = Shown | Gone


def _person_key(mission_id, public_id):
    return f"live:{mission_id}:person:{public_id}"


def _people_key(mission_id):
    return f"live:{mission_id}:people"


def _session_key(session_id):
    return f"live:session:{session_id}"


def _session_entry(mission_id, public_id):
    return json.dumps([mission_id, public_id])


class _Person:
    """A person's hash as read inside a transaction, with expired phones dropped."""

    def __init__(self, data, now_ms):
        self.holder = data.get(HOLDER)
        self.phones = {}
        self.expired = []
        for field, value in data.items():
            if not field.startswith(POS):
                continue
            session_id = field.removeprefix(POS)
            position = Position(**json.loads(value))
            if now_ms - position.received_ms >= EXPIRE_MS:
                self.expired.append(session_id)
            else:
                self.phones[session_id] = position

    def freshest(self, now_ms, within_ms=None):
        """The most recently updated phone other than the holder (updated within ``within_ms``)."""
        others = [
            (position.received_ms, session_id)
            for session_id, position in self.phones.items()
            if session_id != self.holder
            and (within_ms is None or now_ms - position.received_ms < within_ms)
        ]
        return max(others)[1] if others else None


class LiveStore:
    """Sync store for live positions.

    ``client`` is a redis-py client made with ``decode_responses=True``.
    """

    def __init__(self, client):
        self.client = client

    def put(self, mission_id, public_id, session_id, position, now_ms):
        key = _person_key(mission_id, public_id)

        def update(pipe):
            person = _Person(pipe.hgetall(key), now_ms)
            stored = person.phones.get(session_id)
            if stored is not None:
                if now_ms - stored.received_ms < MIN_INTERVAL_MS:
                    raise RateLimited
                if position.at < stored.at:
                    return None
            person.phones[session_id] = position
            holder = person.phones.get(person.holder)
            takes_over = holder is None or now_ms - holder.received_ms >= SILENT_MS
            if takes_over:
                person.holder = session_id
            pipe.multi()
            self._write(pipe, key, mission_id, public_id, person, sessions=[session_id])
            if person.holder == session_id:
                return Shown(public_id, position)
            return None

        return self.client.transaction(update, key, value_from_callable=True)

    def stop(self, mission_id, public_id, session_id, now_ms):
        key = _person_key(mission_id, public_id)

        def update(pipe):
            person = _Person(pipe.hgetall(key), now_ms)
            was_holder = person.holder == session_id
            person.phones.pop(session_id, None)
            change = None
            if was_holder:
                person.holder = person.freshest(now_ms, within_ms=SILENT_MS)
                change = self._shown(public_id, person) or Gone(public_id)
            pipe.multi()
            pipe.hdel(key, POS + session_id)
            pipe.srem(_session_key(session_id), _session_entry(mission_id, public_id))
            self._write(pipe, key, mission_id, public_id, person)
            return change

        return self.client.transaction(update, key, value_from_callable=True)

    def clear_member(self, mission_id, public_id):
        key = _person_key(mission_id, public_id)

        def update(pipe):
            data = pipe.hgetall(key)
            sessions = [field.removeprefix(POS) for field in data if field.startswith(POS)]
            pipe.multi()
            pipe.delete(key)
            pipe.srem(_people_key(mission_id), public_id)
            entry = _session_entry(mission_id, public_id)
            for session_id in sessions:
                pipe.srem(_session_key(session_id), entry)
            return Gone(public_id) if data.get(HOLDER) else None

        return self.client.transaction(update, key, value_from_callable=True)

    def clear_session(self, session_id, now_ms):
        changes = []
        for entry in self.client.smembers(_session_key(session_id)):
            mission_id, public_id = json.loads(entry)
            change = self.stop(mission_id, public_id, session_id, now_ms)
            if change is not None:
                changes.append((mission_id, change))
        self.client.delete(_session_key(session_id))
        return changes

    def clear_mission(self, mission_id):
        for public_id in self.client.smembers(_people_key(mission_id)):
            self.clear_member(mission_id, public_id)
        self.client.delete(_people_key(mission_id))

    def snapshot(self, mission_id, now_ms):
        shown = []
        for public_id in self.client.smembers(_people_key(mission_id)):
            person = _Person(self.client.hgetall(_person_key(mission_id, public_id)), now_ms)
            if (change := self._shown(public_id, person)) is not None:
                shown.append(change)
        return shown

    def sweep(self, mission_id, now_ms):
        changes = []
        for public_id in self.client.smembers(_people_key(mission_id)):
            change = self._sweep_person(mission_id, public_id, now_ms)
            if change is not None:
                changes.append(change)
        return changes

    def _sweep_person(self, mission_id, public_id, now_ms):
        key = _person_key(mission_id, public_id)

        def update(pipe):
            person = _Person(pipe.hgetall(key), now_ms)
            holder = person.phones.get(person.holder)
            change = None
            if person.holder is not None and holder is None:
                # The holder expired: the freshest phone left takes over, however stale.
                person.holder = person.freshest(now_ms)
                change = self._shown(public_id, person) or Gone(public_id)
            elif holder is not None and now_ms - holder.received_ms >= SILENT_MS:
                if (fresh := person.freshest(now_ms, within_ms=SILENT_MS)) is not None:
                    person.holder = fresh
                    change = self._shown(public_id, person)
            if change is None and not person.expired and person.phones:
                return None
            pipe.multi()
            self._write(pipe, key, mission_id, public_id, person)
            return change

        return self.client.transaction(update, key, value_from_callable=True)

    @staticmethod
    def _shown(public_id, person):
        position = person.phones.get(person.holder)
        return Shown(public_id, position) if position is not None else None

    @staticmethod
    def _write(pipe, key, mission_id, public_id, person, sessions=()):
        """Queue the person's new state; ``sessions`` are phones whose position changed."""
        entry = _session_entry(mission_id, public_id)
        for session_id in person.expired:
            pipe.hdel(key, POS + session_id)
            pipe.srem(_session_key(session_id), entry)
        if not person.phones:
            pipe.delete(key)
            pipe.srem(_people_key(mission_id), public_id)
            return
        for session_id in sessions:
            pipe.hset(key, POS + session_id, json.dumps(asdict(person.phones[session_id])))
            pipe.sadd(_session_key(session_id), entry)
            pipe.pexpire(_session_key(session_id), KEY_TTL_MS)
        if person.holder is None:
            pipe.hdel(key, HOLDER)
        else:
            pipe.hset(key, HOLDER, person.holder)
        pipe.pexpire(key, KEY_TTL_MS)
        pipe.sadd(_people_key(mission_id), public_id)
        pipe.pexpire(_people_key(mission_id), KEY_TTL_MS)


@cache
def _client(url):
    return redis.Redis.from_url(url, decode_responses=True)


def get_store():
    """The store on ``settings.REDIS_URL``; one client (and connection pool) per URL."""
    if not settings.REDIS_URL:
        raise RuntimeError("Live positions need REDIS_URL")
    return LiveStore(_client(settings.REDIS_URL))
