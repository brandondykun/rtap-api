"""Error reporting to Sentry, and what is stripped before anything leaves the server.

Nothing that identifies a person or says where they are is sent, as in the app
(map/src/lib/monitoring/redact.ts): no request bodies, users, cookies or unlisted
headers; grids, coordinates, email addresses and tokens in any text are replaced.
"""

import re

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


def redact(text: str) -> str:
    """Replaces tokens, emails, grids and coordinates in `text`.

    Tokens go first, so their digits are never read as coordinates.
    """
    text = TOKEN.sub("[token]", text)
    text = EMAIL.sub("[email]", text)
    text = MGRS.sub("[grid]", text)
    return DECIMAL_COORD.sub("[coord]", text)


def _redact_value(value):
    return redact(value) if isinstance(value, str) else value


def before_breadcrumb(crumb: dict, hint: dict) -> dict:
    if isinstance(crumb.get("message"), str):
        crumb["message"] = redact(crumb["message"])
    if isinstance(crumb.get("data"), dict):
        crumb["data"] = {key: _redact_value(value) for key, value in crumb["data"].items()}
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
        if isinstance(logentry.get("params"), list):
            logentry["params"] = [_redact_value(p) for p in logentry["params"]]

    if isinstance(event.get("message"), str):
        event["message"] = redact(event["message"])

    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        before_breadcrumb(crumb, {})

    return event
