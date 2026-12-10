"""Live positions in Redis, one marker per person.

Keys:

- ``live:{mission}:pos:{public_id}:{session}``: one phone's last position (JSON). Only that phone's
  own update writes it, with a TTL running out 24 hours after its ``received_ms``, so no write by
  another phone keeps it alive.
- ``live:{mission}:person:{public_id}``: a hash with a ``phone:{session}`` field per phone, the
  ``holder`` field naming the phone teammates see, and a ``rev`` counter bumped by every change. It
  holds no position. Its TTL is the newest phone's expiry plus ``GRACE_MS``, so a sweep can still
  see the holder and report ``Gone`` once the last position has expired.
- ``live:{mission}:people`` and ``live:session:{session}``: indexes of people with a hash in a
  mission, and of the missions and people a phone shared as. They hold ids only, and entries may
  point at hashes that are already gone, which readers skip.

Every change to a person runs as a WATCH/MULTI transaction on the person hash, and every
transaction writes that hash. So two phones putting at once can't both become holder, and only the
caller whose transaction made a change reports it. (A Lua script would do the same, but fakeredis
can't run Lua without the lupa package.)

Expiry and silence are decided from each position's ``received_ms`` against the caller's
``now_ms``. A position past its 24 hours counts as gone even if Redis hasn't dropped it yet.
"""

import json
from dataclasses import asdict, dataclass
from functools import cache

import redis
from django.conf import settings

EXPIRE_MS = 24 * 60 * 60 * 1000  # a silent position stays shown, dimmed, for 24 hours
SILENT_MS = 60_000
MIN_INTERVAL_MS = 1000
GRACE_MS = 60_000

HOLDER = "holder"
PHONE = "phone:"
REV = "rev"


class LiveUnavailable(RuntimeError):
    """Live locations are on but have no Redis to use (``REDIS_URL`` unset)."""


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
    source: str = "live"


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


def _phone_key(mission_id, public_id, session_id):
    return f"live:{mission_id}:pos:{public_id}:{session_id}"


def _people_key(mission_id):
    return f"live:{mission_id}:people"


def _session_key(session_id):
    return f"live:session:{session_id}"


def _session_entry(mission_id, public_id):
    return json.dumps([mission_id, public_id])


class _Person:
    """A person's state as read inside a transaction, with expired phones set aside."""

    def __init__(self, pipe, mission_id, public_id, now_ms):
        self.mission_id = mission_id
        self.public_id = public_id
        self.key = _person_key(mission_id, public_id)
        data = pipe.hgetall(self.key)
        self.holder = data.get(HOLDER)
        sessions = [field.removeprefix(PHONE) for field in data if field.startswith(PHONE)]
        values = pipe.mget([self.phone_key(s) for s in sessions]) if sessions else []
        self.phones = {}
        self.expired = []
        for session_id, value in zip(sessions, values, strict=True):
            position = Position(**json.loads(value)) if value is not None else None
            if position is None or now_ms - position.received_ms >= EXPIRE_MS:
                self.expired.append(session_id)
            else:
                self.phones[session_id] = position

    def phone_key(self, session_id):
        return _phone_key(self.mission_id, self.public_id, session_id)

    def resolve(self, now_ms):
        """The phone that should hold the marker now (or None), by the holder rule.

        The holder keeps the marker until it stops, expires or has been silent for 60 s. Then the
        most recently updated other phone takes it if that phone was updated within 60 s. A silent
        holder with no such phone stays shown; a stopped or expired one leaves nobody shown.
        """
        holder = self.phones.get(self.holder)
        if holder is not None and now_ms - holder.received_ms < SILENT_MS:
            return self.holder
        fresh = [
            (position.received_ms, session_id)
            for session_id, position in self.phones.items()
            if session_id != self.holder and now_ms - position.received_ms < SILENT_MS
        ]
        if fresh:
            return max(fresh)[1]
        return self.holder if holder is not None else None

    def shown(self):
        position = self.phones.get(self.holder)
        return Shown(self.public_id, position) if position is not None else None


class LiveStore:
    """Sync store for live positions.

    ``client`` is a redis-py client made with ``decode_responses=True``.
    """

    def __init__(self, client):
        self.client = client

    def put(self, mission_id, public_id, session_id, position, now_ms):
        def update(pipe):
            person = _Person(pipe, mission_id, public_id, now_ms)
            stored = person.phones.get(session_id)
            if stored is not None:
                if now_ms - stored.received_ms < MIN_INTERVAL_MS:
                    raise RateLimited
                # An older fix is out of order and dropped, except the open map's after a background
                # one: back in front, a still device's map re-sends its last fix from before it went
                # to the background (older than the background fixes since), and teammates should
                # see it live again at once.
                back_in_front = position.source == "live" and stored.source == "background"
                if position.at < stored.at and not back_in_front:
                    return None
            if session_id in person.expired:
                person.expired.remove(session_id)
            person.phones[session_id] = position
            person.holder = person.resolve(now_ms) or session_id
            pipe.multi()
            ttl = position.received_ms + EXPIRE_MS - now_ms
            pipe.set(person.phone_key(session_id), json.dumps(asdict(position)), px=max(ttl, 1))
            pipe.hset(person.key, PHONE + session_id, 1)
            entry = _session_entry(mission_id, public_id)
            pipe.sadd(_session_key(session_id), entry)
            pipe.pexpire(_session_key(session_id), EXPIRE_MS + GRACE_MS)
            pipe.sadd(_people_key(mission_id), public_id)
            pipe.pexpire(_people_key(mission_id), EXPIRE_MS + GRACE_MS)
            self._write(pipe, person, now_ms)
            return Shown(public_id, position) if person.holder == session_id else None

        return self._transaction(mission_id, public_id, update)

    def stop(self, mission_id, public_id, session_id, now_ms):
        def update(pipe):
            person = _Person(pipe, mission_id, public_id, now_ms)
            person.phones.pop(session_id, None)
            person.expired.append(session_id)
            return self._settle(pipe, person, now_ms)

        return self._transaction(mission_id, public_id, update)

    def release(self, mission_id, public_id, session_id, now_ms):
        """The phone's connection ended without a stop (app closed, signal lost).

        If another phone of the person was updated within 60 s, this phone is dropped as by
        ``stop``, so that phone takes the marker at once. Otherwise nothing changes: the position
        stays stored and shown, goes silent after 60 s and is gone once it expires.
        """

        def update(pipe):
            person = _Person(pipe, mission_id, public_id, now_ms)
            fresh = any(
                other != session_id and now_ms - position.received_ms < SILENT_MS
                for other, position in person.phones.items()
            )
            if not fresh:
                return None
            person.phones.pop(session_id, None)
            person.expired.append(session_id)
            return self._settle(pipe, person, now_ms)

        return self._transaction(mission_id, public_id, update)

    def clear_member(self, mission_id, public_id):
        def update(pipe):
            person = _Person(pipe, mission_id, public_id, now_ms=0)
            pipe.multi()
            pipe.delete(person.key)
            pipe.srem(_people_key(mission_id), public_id)
            for session_id in [*person.phones, *person.expired]:
                pipe.delete(person.phone_key(session_id))
                pipe.srem(_session_key(session_id), _session_entry(mission_id, public_id))
            return Gone(public_id) if person.holder else None

        return self._transaction(mission_id, public_id, update)

    def clear_session(self, session_id, now_ms):
        changes = []
        for entry in self.client.smembers(_session_key(session_id)):
            mission_id, public_id = json.loads(entry)
            change = self.stop(mission_id, public_id, session_id, now_ms)
            if change is not None:
                changes.append((mission_id, change))
        return changes

    def clear_mission(self, mission_id):
        """Clear every person's positions in the mission; the ``Gone`` for each one shown."""
        changes = []
        for public_id in self.client.smembers(_people_key(mission_id)):
            change = self.clear_member(mission_id, public_id)
            if change is not None:
                changes.append(change)
        return changes

    def snapshot(self, mission_id, now_ms):
        """Each person's holder position, as the next sweep would leave it."""
        shown = []
        for public_id in self.client.smembers(_people_key(mission_id)):
            person = _Person(self.client, mission_id, public_id, now_ms)
            person.holder = person.resolve(now_ms)
            if (change := person.shown()) is not None:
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
        def update(pipe):
            person = _Person(pipe, mission_id, public_id, now_ms)
            if person.resolve(now_ms) == person.holder and not person.expired and person.phones:
                return None
            return self._settle(pipe, person, now_ms)

        return self._transaction(mission_id, public_id, update)

    def _transaction(self, mission_id, public_id, update):
        key = _person_key(mission_id, public_id)
        return self.client.transaction(update, key, value_from_callable=True)

    def _settle(self, pipe, person, now_ms):
        """Apply the holder rule, queue the new state and return the change teammates see."""
        was_holder = person.holder
        person.holder = person.resolve(now_ms)
        pipe.multi()
        self._write(pipe, person, now_ms)
        if person.holder == was_holder:
            return None
        return person.shown() or Gone(person.public_id)

    @staticmethod
    def _write(pipe, person, now_ms):
        """Queue the person's hash, dropping expired or stopped phones."""
        entry = _session_entry(person.mission_id, person.public_id)
        for session_id in person.expired:
            pipe.delete(person.phone_key(session_id))
            pipe.hdel(person.key, PHONE + session_id)
            pipe.srem(_session_key(session_id), entry)
        if not person.phones:
            pipe.delete(person.key)
            pipe.srem(_people_key(person.mission_id), person.public_id)
            return
        if person.holder is None:
            pipe.hdel(person.key, HOLDER)
        else:
            pipe.hset(person.key, HOLDER, person.holder)
        pipe.hincrby(person.key, REV, 1)
        newest = max(position.received_ms for position in person.phones.values())
        pipe.pexpire(person.key, newest + EXPIRE_MS + GRACE_MS - now_ms)


# A Redis that stops answering fails the call in seconds instead of hanging the caller.
SOCKET_TIMEOUT_S = 2


@cache
def _client(url):
    return redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=SOCKET_TIMEOUT_S,
        socket_timeout=SOCKET_TIMEOUT_S,
    )


def get_store():
    """The store on ``settings.REDIS_URL``; one client (and connection pool) per URL."""
    if not settings.REDIS_URL:
        raise LiveUnavailable("Live positions need REDIS_URL")
    return LiveStore(_client(settings.REDIS_URL))
