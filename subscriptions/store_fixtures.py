"""Recorded RevenueCat events (subscriptions/fixtures/revenuecat/*.json) for tests and
`manage.py replay_store_event`.

Each file holds `webhook` (the POST body RevenueCat sends) and `subscriber` (what its REST API
answers for the customer after that event). `$USER` stands for the customer's app user id.
`load` moves every date so the event happens at `now`, and swaps in a user."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "revenuecat"
USER = "$USER"


def names() -> list[str]:
    return sorted(p.stem for p in FIXTURES.glob("*.json"))


def _shift(value, key: str, delta: timedelta, user: str):
    if isinstance(value, dict):
        return {k: _shift(v, k, delta, user) for k, v in value.items()}
    if isinstance(value, list):
        return [_shift(v, key, delta, user) for v in value]
    if isinstance(value, str):
        if value == USER:
            return user
        if key.endswith(("_date", "_at", "first_seen")):
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (when + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        return value
    if isinstance(value, int) and not isinstance(value, bool) and key.endswith("_ms"):
        return value + int(delta.total_seconds() * 1000)
    return value


def load(name_or_path: str, *, user: str, now: datetime | None = None, fresh_id: bool = True):
    """(webhook payload, subscriber) from a fixture name or a path to a recorded file. The event
    gets a new id unless `fresh_id` is off, so a replay is processed again."""
    path = Path(name_or_path)
    if not path.suffix:
        path = FIXTURES / f"{name_or_path}.json"
    data = json.loads(path.read_text())
    now = now or datetime.now(UTC)
    happened = datetime.fromtimestamp(data["webhook"]["event"]["event_timestamp_ms"] / 1000, UTC)
    delta = now.replace(microsecond=0) - happened
    webhook = _shift(data["webhook"], "", delta, user)
    subscriber = _shift(data["subscriber"], "", delta, user)
    if fresh_id:
        webhook["event"]["id"] = str(uuid.uuid4())
    return webhook, subscriber
