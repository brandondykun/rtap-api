"""What leaves the server for Sentry: nothing that identifies a person or says where they are."""

from core.monitoring import before_breadcrumb, before_send, redact


def test_redact_grids_coordinates_emails_and_tokens():
    assert redact("at 18S UJ 23480 06470 now") == "at [grid] now"
    assert redact("lat 38.8977123, lng -77.0365298") == "lat [coord], lng [coord]"
    assert redact("for viper1@ridgeline.team") == "for [email]"
    assert redact("token eyJhbGciOi.eyJzdWIiOi.sig-part") == "token [token]"
    assert redact("took 1.5 s, version 2.3") == "took 1.5 s, version 2.3"


def test_before_send_drops_body_user_cookies_and_unlisted_headers():
    event = {
        "request": {
            "url": "https://api/x?email=a@b.co",
            "query_string": "email=a@b.co",
            "data": {"lat": 38.8977123},
            "cookies": {"s": "1"},
            "env": {"REMOTE_ADDR": "1.2.3.4"},
            "headers": {
                "Authorization": "Bearer eyJa.eyJb.c",
                "X-Revenuecat-Auth": "x",
                "User-Agent": "RTAP/1",
                "Content-Type": "application/json",
            },
        },
        "user": {"id": "u1", "ip_address": "1.2.3.4"},
    }
    out = before_send(event, {})
    assert "data" not in out["request"]
    assert "cookies" not in out["request"]
    assert "env" not in out["request"]
    assert out["request"]["headers"] == {"User-Agent": "RTAP/1", "Content-Type": "application/json"}
    assert out["request"]["query_string"] == "email=[email]"
    assert out["request"]["url"] == "https://api/x?email=[email]"
    assert "user" not in out


def test_before_send_redacts_exception_values_log_messages_and_breadcrumbs():
    event = {
        "exception": {"values": [{"type": "ValueError", "value": "bad lat 38.8977123"}]},
        "logentry": {
            "message": "Failed for %s",
            "params": ["viper1@ridgeline.team"],
            "formatted": "Failed for viper1@ridgeline.team",
        },
        "message": "at 18S UJ 23480 06470",
        "breadcrumbs": {
            "values": [{"message": "moved to 38.8977123", "data": {"to": "a@b.co", "n": 3}}]
        },
    }
    out = before_send(event, {})
    assert out["exception"]["values"][0]["value"] == "bad lat [coord]"
    assert out["logentry"] == {
        "message": "Failed for %s",
        "params": ["[email]"],
        "formatted": "Failed for [email]",
    }
    assert out["message"] == "at [grid]"
    assert out["breadcrumbs"]["values"][0] == {
        "message": "moved to [coord]",
        "data": {"to": "[email]", "n": 3},
    }


def test_before_send_leaves_a_bare_event_alone():
    assert before_send({"level": "info", "message": "Sentry check"}, {}) == {
        "level": "info",
        "message": "Sentry check",
    }
    assert before_send({}, {}) == {}


def test_before_breadcrumb_redacts_message_and_data():
    assert before_breadcrumb({"message": "a@b.co", "data": {"q": "38.8977123"}}, {}) == {
        "message": "[email]",
        "data": {"q": "[coord]"},
    }
