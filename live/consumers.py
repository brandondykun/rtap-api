from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings


class LiveConsumer(AsyncWebsocketConsumer):
    """Placeholder until the real consumer lands: accepts, then closes unless live is enabled."""

    async def connect(self):
        await self.accept()
        if not settings.LIVE_LOCATIONS_ENABLED:
            await self.close(code=4005, reason="live_unavailable")
