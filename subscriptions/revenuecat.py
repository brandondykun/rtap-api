"""RevenueCat's REST API (v1): the current state of a customer's purchases.

The webhook only says something changed; the customer record says what is true now, so events
can arrive twice or out of order without harm."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings

API_URL = "https://api.revenuecat.com/v1"
TIMEOUT_SECONDS = 10


class RevenueCatError(Exception):
    """The customer couldn't be fetched; the event is kept and RevenueCat retries it."""


def fetch_subscriber(app_user_id: str) -> dict:
    """The `subscriber` object of GET /v1/subscribers/{app_user_id}."""
    if not settings.REVENUECAT_API_KEY:
        raise RevenueCatError("REVENUECAT_API_KEY isn't set.")
    request = Request(
        f"{API_URL}/subscribers/{quote(app_user_id, safe='')}",
        headers={
            "Authorization": f"Bearer {settings.REVENUECAT_API_KEY}",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except HTTPError as error:
        raise RevenueCatError(f"RevenueCat answered {error.code}.") from error
    except (URLError, TimeoutError, ValueError) as error:
        raise RevenueCatError(f"RevenueCat couldn't be reached: {error}") from error
    subscriber = body.get("subscriber") if isinstance(body, dict) else None
    if not isinstance(subscriber, dict):
        raise RevenueCatError("RevenueCat's answer had no subscriber.")
    return subscriber
