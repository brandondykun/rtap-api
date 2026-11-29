import fakeredis
import pytest
import pytest_asyncio
from channels.testing import WebsocketCommunicator
from django.test import override_settings

from config.asgi import application
from live import consumers, hooks
from live.store import LiveStore

T = 1_700_000_000_000


@pytest.fixture
def live_on():
    with override_settings(LIVE_LOCATIONS_ENABLED=True):
        yield


@pytest.fixture
def store(monkeypatch):
    """A fakeredis store, handed to every consumer in the test."""
    live_store = LiveStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(consumers, "get_store", lambda: live_store)
    monkeypatch.setattr(hooks, "get_store", lambda: live_store)
    return live_store


class Clock:
    """The consumer's clock (``live.consumers.now_ms``), moved by hand."""

    def __init__(self, monkeypatch):
        self.ms = T
        monkeypatch.setattr(consumers, "now_ms", lambda: self.ms)

    def advance(self, ms):
        self.ms += ms
        return self.ms


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


class Phone:
    """One app connection to the live socket."""

    def __init__(self, communicator):
        self.communicator = communicator

    async def send(self, message):
        await self.communicator.send_json_to(message)

    async def receive(self):
        return await self.communicator.receive_json_from(timeout=1)

    async def closed(self):
        message = await self.communicator.receive_output(timeout=1)
        assert message["type"] == "websocket.close", message
        return message["code"], message["reason"]

    async def nothing(self):
        assert await self.communicator.receive_nothing(timeout=0.1)

    async def disconnect(self):
        await self.communicator.disconnect()


_open = []


@pytest_asyncio.fixture
async def hang_up():
    """Disconnect every phone the test opened, so no consumer outlives its test."""
    yield
    while _open:
        await _open.pop().disconnect()


async def open_phone(mission_id, token=None):
    """Connect, and send the auth message when given a token (needs the hang_up fixture)."""
    communicator = WebsocketCommunicator(application, f"/ws/v1/live/?mission={mission_id}")
    connected, _ = await communicator.connect()
    assert connected
    phone = Phone(communicator)
    _open.append(phone)
    if token is not None:
        await phone.send({"type": "auth", "token": token})
    return phone
