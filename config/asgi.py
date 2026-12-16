"""
ASGI config for config project.

It exposes the ASGI callable as a module-level variable named ``application``: HTTP goes to
Django, WebSockets to the live routes. No origin check: the app's websocket client sends no
Origin header, and the connection authenticates with a token in its first message.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os

from channels.routing import ProtocolTypeRouter, URLRouter
from django.core.asgi import get_asgi_application
from sentry_sdk.integrations.asgi import SentryAsgiMiddleware

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Initialise Django before importing anything that touches models.
django_asgi_application = get_asgi_application()

from live.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter(
    {
        "http": django_asgi_application,
        # Uncaught errors in a live consumer reach Sentry (a pass-through while it is off).
        "websocket": SentryAsgiMiddleware(URLRouter(websocket_urlpatterns)),
    }
)
