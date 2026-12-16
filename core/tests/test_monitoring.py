"""What leaves the server for Sentry: nothing that identifies a person or says where they are."""

import json
import logging

import pytest
import sentry_sdk
from django.http import HttpResponse
from django.urls import path

from core.monitoring import before_breadcrumb, before_send, init_sentry, redact, traces_rate


def _boom(request):
    raise ValueError("bad lat 38.8977123")


def _fine(request):
    return HttpResponse("ok")


urlpatterns = [path("boom/", _boom), path("fine/", _fine)]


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
    assert out["logentry"] == {"message": "Failed for %s", "formatted": "Failed for [email]"}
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


def test_init_without_dsn_does_nothing():
    assert init_sentry("", "test", "", 0.0) is False
    assert not sentry_sdk.get_client().is_active()


def test_init_sets_the_privacy_options(sentry_events):
    opts = sentry_sdk.get_client().options
    assert opts["environment"] == "test"
    assert opts["release"] == "abc123"
    assert opts["traces_sample_rate"] == 0.0
    assert opts["max_request_body_size"] == "never"
    collected = opts["data_collection"]
    assert collected["user_info"] is False
    assert collected["cookies"] == {"mode": "off"}
    assert collected["http_bodies"] == []
    assert collected["database_query_data"] is False
    assert collected["stack_frame_variables"] is False
    assert collected["http_headers"]["request"]["mode"] == "allowlist"


@pytest.mark.parametrize(
    ("raw", "rate"), [("", 0.0), ("abc", 0.0), ("0.2", 0.2), ("5", 1.0), ("-1", 0.0)]
)
def test_traces_rate(raw, rate):
    assert traces_rate(raw) == rate


@pytest.mark.django_db
def test_a_500_reports_scrubbed(sentry_events, client, settings):
    settings.ROOT_URLCONF = __name__
    client.raise_request_exception = False
    response = client.post(
        "/boom/?email=a@b.co",
        data={"lat": 38.8977123},
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer eyJa.eyJb.c",
        HTTP_COOKIE="sessionid=1",
    )
    assert response.status_code == 500
    event = sentry_events[-1]
    exc = event["exception"]["values"][-1]
    assert exc["value"] == "bad lat [coord]"
    headers = {k.lower() for k in event["request"].get("headers", {})}
    assert "authorization" not in headers
    assert "cookie" not in headers
    assert "data" not in event["request"]
    assert "cookies" not in event["request"]
    assert "a@b.co" not in event["request"].get("query_string", "")
    assert "user" not in event
    assert all("vars" not in frame for frame in exc["stacktrace"]["frames"])


@pytest.mark.django_db
def test_a_4xx_is_not_reported(sentry_events, client, settings):
    settings.ROOT_URLCONF = __name__
    assert client.get("/missing/").status_code == 404
    assert sentry_events == []


def test_a_logged_exception_reports(sentry_events):
    try:
        raise RuntimeError("purge failed for viper1@ridgeline.team")
    except RuntimeError:
        logging.getLogger("accounts").exception("Failed to purge account %s.", "u1")
    assert sentry_events[-1]["exception"]["values"][-1]["value"] == "purge failed for [email]"


def test_disallowed_host_is_not_reported(sentry_events):
    logging.getLogger("django.security.DisallowedHost").error("Invalid HTTP_HOST header: '1.2.3.4'")
    assert sentry_events == []


def test_log_params_of_any_type_never_leave_raw(sentry_events):
    log = logging.getLogger("live")
    log.error("bad pos %s %s", 38.8977123, "a@b.co")
    log.error("at %(lat)s", {"lat": "38.8977123"})
    first, second = sentry_events[-2:]
    assert "params" not in first["logentry"]
    assert first["logentry"]["formatted"] == "bad pos [coord] [email]"
    assert "params" not in second["logentry"]
    assert second["logentry"]["formatted"] == "at [coord]"


def test_extra_is_scrubbed_and_the_command_line_is_not_sent(sentry_events, monkeypatch):
    monkeypatch.setattr("sys.argv", ["manage.py", "dev_grant", "viper1@ridgeline.team"])
    logging.getLogger("accounts").error(
        "grant failed", extra={"where": {"lat": 38.8977123}, "who": "a@b.co"}
    )
    # Everything but stack traces (whose code context is this test's own source).
    event = {k: v for k, v in sentry_events[-1].items() if k not in ("threads", "exception")}
    sent = json.dumps(event)
    for raw in ("viper1@ridgeline.team", "38.8977123", "a@b.co"):
        assert raw not in sent
    assert "sys.argv" not in sentry_events[-1].get("extra", {})


def test_before_breadcrumb_redacts_nested_data():
    crumb = {"data": {"where": {"g": "18S UJ 23480 06470", "n": [38.8977123, 2]}}}
    assert before_breadcrumb(crumb, {}) == {"data": {"where": {"g": "[grid]", "n": ["[coord]", 2]}}}
