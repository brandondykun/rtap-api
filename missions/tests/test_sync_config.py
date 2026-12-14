from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[2] / "powersync" / "sync-config.yaml"


def _queries():
    config = yaml.safe_load(CONFIG.read_text())
    return config["streams"]["my_missions"]["queries"]


def _one(fragment):
    found = [q for q in _queries() if fragment in q]
    assert len(found) == 1, found
    return found[0]


def test_stream_syncs_members_without_user_id():
    query = _one("mission_members AS synced_mission_members")
    columns = query.split(" FROM ")[0]
    assert "user_id" not in columns
    for column in (
        "CAST(id AS TEXT) AS id",
        "mission_id",
        "public_id",
        "callsign",
        "first_name",
        "last_name",
        "rank",
        "is_owner",
        "state",
        "departure_reason",
        "CAST(departure_token AS TEXT) AS departure_token",
        "joined_at",
    ):
        assert column in columns
    where = query.split(" WHERE ")[1]
    assert "mission_id IN mine" in where
    # Others' departing rows are filtered; the user's own row is sent in any state.
    assert "state = 'active'" in where
    assert "user_id = auth.user_id()" in where


def test_stream_syncs_the_switch_and_owner_on_missions():
    columns = _one("FROM missions AS synced_missions").split(" FROM ")[0]
    assert "members_can_invite" in columns
    assert "owner_public_id" in columns


def test_stream_syncs_the_join_code_to_members():
    # Members show the mission's QR from the phone (offline, and a reset arrives on its own); the
    # same people the join-code endpoint serves, as any request to join still needs a yes.
    columns = _one("FROM missions AS synced_missions").split(" FROM ")[0]
    assert "join_code" in columns


def test_stream_syncs_whether_the_mission_runs():
    # Members' phones tell whether a mission runs from these, without asking the server.
    columns = _one("FROM missions AS synced_missions").split(" FROM ")[0]
    for c in ("started_at", "ended_at", "runs_until"):
        assert c in columns
    assert "last_activity_at" not in columns


def test_stream_syncs_the_member_s_mission_identity():
    columns = _one("mission_members AS synced_mission_members").split(" FROM ")[0]
    for c in (
        "mission_callsign",
        "mission_rank",
        "callsign_note",
        "mission_role",
        "mission_leader",
    ):
        assert c in columns


def test_sync_config_sends_sync_only():
    columns = _one("FROM missions AS synced_missions").split(" FROM ")[0]
    for c in ("sync_only", "uncovered_since"):
        assert c in columns


def test_sync_config_has_location_stopped_at():
    # Members' phones learn the owner stopped everyone's location sharing even while offline.
    columns = _one("FROM missions AS synced_missions").split(" FROM ")[0]
    assert "location_stopped_at" in columns


def test_inbox_stream_sends_each_user_only_their_own_stamp():
    stream = yaml.safe_load(CONFIG.read_text())["streams"]["my_inbox"]
    assert stream["auto_subscribe"] is True
    [query] = stream["queries"]
    columns, rest = query.split(" FROM ")
    assert "CAST(id AS TEXT) AS id" in columns and "changed_at" in columns
    assert rest.startswith("user_inboxes AS synced_inbox ")
    assert rest.split(" WHERE ")[1] == "id = auth.user_id()"
