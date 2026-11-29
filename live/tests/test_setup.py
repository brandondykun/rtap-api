import uuid

import pytest
from channels.testing import WebsocketCommunicator
from django.test import override_settings

from config.asgi import application
from config.settings import channel_layers

ORIGIN = [(b"origin", b"http://localhost")]

# Channels closes stale database connections around every consumer message, so a socket test
# needs database access even when the consumer never queries.
pytestmark = pytest.mark.django_db


@pytest.mark.asyncio
async def test_asgi_routes_live_websocket():
    communicator = WebsocketCommunicator(
        application, f"/ws/v1/live/?mission={uuid.uuid4()}", headers=ORIGIN
    )
    connected, _ = await communicator.connect()
    assert connected
    message = await communicator.receive_output()
    assert message == {"type": "websocket.close", "code": 4005, "reason": "live_unavailable"}


@pytest.mark.asyncio
async def test_websocket_without_origin_header_is_accepted():
    communicator = WebsocketCommunicator(application, f"/ws/v1/live/?mission={uuid.uuid4()}")
    connected, _ = await communicator.connect()
    assert connected
    message = await communicator.receive_output()
    assert message == {"type": "websocket.close", "code": 4005, "reason": "live_unavailable"}


@pytest.mark.asyncio
@override_settings(LIVE_LOCATIONS_ENABLED=True)
async def test_live_websocket_stays_open_when_enabled(store):
    communicator = WebsocketCommunicator(
        application, f"/ws/v1/live/?mission={uuid.uuid4()}", headers=ORIGIN
    )
    connected, _ = await communicator.connect()
    assert connected
    assert await communicator.receive_nothing()
    await communicator.disconnect()


def test_redis_channel_layer_has_socket_timeouts():
    """Connecting fails within 2 s; reads wait longer than channels_redis's 5 s blocking pop."""
    from channels_redis.core import RedisChannelLayer
    from channels_redis.utils import create_pool

    layers = channel_layers("redis://localhost:6379/0")
    config = layers["default"]["CONFIG"]
    assert layers["default"]["BACKEND"] == "channels_redis.core.RedisChannelLayer"
    assert config["hosts"] == [
        {"address": "redis://localhost:6379/0", "socket_connect_timeout": 2, "socket_timeout": 10}
    ]
    assert config["hosts"][0]["socket_timeout"] > RedisChannelLayer.brpop_timeout
    kwargs = create_pool(config["hosts"][0]).connection_kwargs
    assert kwargs["socket_connect_timeout"] == 2
    assert kwargs["socket_timeout"] == 10


def test_in_memory_channel_layer_without_redis():
    assert channel_layers(None) == {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
