import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from core.monitoring import init_sentry


class _Capture(Transport):
    """Keeps the events Sentry would send, instead of sending them."""

    def __init__(self, options=None):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        self.events.extend(item.payload.json for item in envelope.items if item.type == "event")


@pytest.fixture
def sentry_events():
    """Sentry on (environment `test`, release `abc123`) for one test; yields what it would send."""
    transport = _Capture()
    init_sentry("https://public@example.invalid/1", "test", "abc123", 0.0, transport=transport)
    yield transport.events
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)
