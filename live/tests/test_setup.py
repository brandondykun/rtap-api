import uuid

import pytest
from channels.testing import WebsocketCommunicator
from django.test import override_settings

from config.asgi import application

# AllowedHostsOriginValidator refuses a connection with no Origin header.
ORIGIN = [(b"origin", b"http://localhost")]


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
@override_settings(LIVE_LOCATIONS_ENABLED=True)
async def test_live_websocket_stays_open_when_enabled():
    communicator = WebsocketCommunicator(
        application, f"/ws/v1/live/?mission={uuid.uuid4()}", headers=ORIGIN
    )
    connected, _ = await communicator.connect()
    assert connected
    assert await communicator.receive_nothing()
    await communicator.disconnect()
