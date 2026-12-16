"""Error reporting to Sentry, and what is stripped before anything leaves the server.

Nothing that identifies a person or says where they are is sent, as in the app
(map/src/lib/monitoring/redact.ts): no request bodies, users, cookies or unlisted
headers; grids, coordinates, email addresses and tokens in any text are replaced.
"""

import logging
import re

import sentry_sdk
from sentry_sdk.integrations.argv import ArgvIntegration
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger_for_events

# Same patterns as the app: zone, latitude band, 100 km square, then up to two digit groups;
# four or more decimals is ~11 m or finer, a position rather than a duration or version.
MGRS = re.compile(
    r"\b\d{1,2}\s?[C-HJ-NP-X]\s?[A-HJ-NP-Z]{2}(?:\s?\d{1,10})?(?:\s\d{1,5})?\b", re.IGNORECASE
)
DECIMAL_COORD = re.compile(r"-?\b\d{1,3}\.\d{4,}\b")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
TOKEN = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*")

# Request headers kept on an event (compared case-insensitively); every other one is dropped.
KEPT_HEADERS = {"user-agent", "content-type", "content-length", "accept", "host"}

# What the SDK itself collects (sentry-sdk 3.x): no user, cookies, bodies, query values or frame
# variables; only the kept headers. before_send strips again, in case a default changes.
DATA_COLLECTION = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "allowlist", "terms": sorted(KEPT_HEADERS)}},
    "http_bodies": [],
    "url_query_params": {"mode": "denylist"},
    "database_query_data": False,
    "stack_frame_variables": False,
}


def traces_rate(raw: str) -> float:
    """`SENTRY_TRACES_SAMPLE_RATE` as a rate from 0 to 1; empty or not a number is 0 (off)."""
    try:
        rate = float(raw)
    except ValueError:
        return 0.0
    return min(max(rate, 0.0), 1.0)


def init_sentry(
    dsn: str, environment: str, release: str, traces_sample_rate: float, *, transport=None
) -> bool:
    """Turns Sentry on when `dsn` is set (otherwise nothing is sent). `transport` is for tests."""
    if not dsn:
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release or None,
        traces_sample_rate=traces_sample_rate,
        data_collection=DATA_COLLECTION,
        max_request_body_size="never",
        before_send=before_send,
        before_breadcrumb=before_breadcrumb,
        # 3.x sends no log line as an event unless told: ERROR and up (logger.exception) become
        # events, INFO and up breadcrumbs; level=None keeps every line out of Sentry's Logs.
        integrations=[
            LoggingIntegration(level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO)
        ],
        # The command line (e.g. `dev_grant <email>`) is never attached to an event.
        disabled_integrations=[ArgvIntegration()],
        transport=transport,
    )
    # Bots asking for the server by its IP: noise, not a fault.
    ignore_logger_for_events("django.security.DisallowedHost")
    return True


def redact(text: str) -> str:
    """Replaces tokens, emails, grids and coordinates in `text`.

    Tokens go first, so their digits are never read as coordinates.
    """
    text = TOKEN.sub("[token]", text)
    text = EMAIL.sub("[email]", text)
    text = MGRS.sub("[grid]", text)
    return DECIMAL_COORD.sub("[coord]", text)


def _scrub(value):
    """`redact` through any depth of dicts and lists; a number that reads as a position too."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(item) for item in value]
    if isinstance(value, int | float) and not isinstance(value, bool):
        text = str(value)
        redacted = redact(text)
        return redacted if redacted != text else value
    return value


def before_breadcrumb(crumb: dict, hint: dict) -> dict:
    if isinstance(crumb.get("message"), str):
        crumb["message"] = redact(crumb["message"])
    if isinstance(crumb.get("data"), dict):
        crumb["data"] = _scrub(crumb["data"])
    return crumb


def before_send(event: dict, hint: dict) -> dict:
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "env"):
            request.pop(key, None)
        if isinstance(request.get("headers"), dict):
            headers = request["headers"].items()
            request["headers"] = {k: v for k, v in headers if k.lower() in KEPT_HEADERS}
        for key in ("query_string", "url"):
            if isinstance(request.get(key), str):
                request[key] = redact(request[key])

    event.pop("user", None)

    for exc in (event.get("exception") or {}).get("values") or []:
        if isinstance(exc.get("value"), str):
            exc["value"] = redact(exc["value"])

    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        for key in ("message", "formatted"):
            if isinstance(logentry.get(key), str):
                logentry[key] = redact(logentry[key])
        # The params are in `formatted` (redacted); kept apart they could be any type, so they go.
        logentry.pop("params", None)

    if "extra" in event:
        event["extra"] = _scrub(event["extra"])

    if isinstance(event.get("message"), str):
        event["message"] = redact(event["message"])

    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        before_breadcrumb(crumb, {})

    return event
