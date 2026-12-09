import json

import pytest

from live import protocol
from live.store import Position

BASE = {"type": "position", "lat": 1, "lon": 2, "heading": None, "accuracy": 5, "at": 1}


def parse(**extra):
    return protocol.parse(json.dumps({**BASE, **extra}))


def test_parse_position_source_defaults_live():
    message = parse()
    assert message.source == "live"
    assert message.ack_stop is None


def test_parse_position_source_background():
    assert parse(source="background").source == "background"
    with pytest.raises(protocol.BadMessage):
        parse(source="x")
    assert parse(ackStop="2026-12-09T10:00:00Z").ack_stop == "2026-12-09T10:00:00Z"
    assert parse(ackStop=None).ack_stop is None
    with pytest.raises(protocol.BadMessage):
        parse(ackStop=5)


def test_broadcast_member_has_source():
    position = Position(1, 2, None, 3, 10, 10, source="background")
    assert protocol.member("p", position, 10)["source"] == "background"
