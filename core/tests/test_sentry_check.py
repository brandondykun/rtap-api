import pytest
from django.core.management import CommandError, call_command


def test_sentry_check_off_without_dsn():
    with pytest.raises(CommandError, match="Sentry is off: set SENTRY_DSN."):
        call_command("sentry_check")


def test_sentry_check_sends_one_message(sentry_events, capsys):
    call_command("sentry_check")
    assert sentry_events[-1]["message"] == "Sentry check from test"
    assert "Sent a check event to Sentry (test)." in capsys.readouterr().out
