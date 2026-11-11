import re
from datetime import timedelta

import pytest
from django.utils import timezone

from accounts import codes
from accounts.codes import can_send, issue_code, verify_code
from accounts.emails import send_confirm_email, send_deletion_scheduled, send_reset_password
from accounts.models import EmailCode
from core.exceptions import ApiError


def assert_api_error(code, fn, *args):
    with pytest.raises(ApiError) as exc:
        fn(*args)
    assert exc.value.get_codes() == code
    assert exc.value.status_code == 400


def test_issue_and_verify(user):
    code = issue_code(user, "confirm_email")
    assert re.fullmatch(r"\d{6}", code)
    verify_code(user, "confirm_email", code)
    assert EmailCode.objects.get().used_at is not None


def test_code_is_stored_hashed(user):
    code = issue_code(user, "confirm_email")
    assert code not in EmailCode.objects.get().code_hash


def test_code_single_use(user):
    code = issue_code(user, "confirm_email")
    verify_code(user, "confirm_email", code)
    assert_api_error("invalid_code", verify_code, user, "confirm_email", code)


def test_code_expires_after_15_minutes(user, monkeypatch):
    code = issue_code(user, "confirm_email")
    later = timezone.now() + timedelta(minutes=15, seconds=1)
    monkeypatch.setattr(codes.timezone, "now", lambda: later)
    assert_api_error("code_expired", verify_code, user, "confirm_email", code)


def test_code_valid_just_before_expiry(user, monkeypatch):
    code = issue_code(user, "confirm_email")
    later = timezone.now() + timedelta(minutes=14, seconds=59)
    monkeypatch.setattr(codes.timezone, "now", lambda: later)
    verify_code(user, "confirm_email", code)


def test_fifth_wrong_try_locks(user):
    code = issue_code(user, "confirm_email")
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(4):
        assert_api_error("invalid_code", verify_code, user, "confirm_email", wrong)
    assert_api_error("too_many_attempts", verify_code, user, "confirm_email", wrong)
    assert_api_error("too_many_attempts", verify_code, user, "confirm_email", code)


def test_new_code_cancels_old(user):
    old = issue_code(user, "confirm_email")
    new = issue_code(user, "confirm_email")
    if old == new:  # 1-in-a-million collision; the old row is still cancelled
        new = issue_code(user, "confirm_email")
    assert_api_error("invalid_code", verify_code, user, "confirm_email", old)
    verify_code(user, "confirm_email", new)


def test_purpose_is_separate(user):
    code = issue_code(user, "confirm_email")
    assert_api_error("invalid_code", verify_code, user, "reset_password", code)


def test_code_is_per_user(user, unconfirmed_user):
    code = issue_code(user, "reset_password")
    assert_api_error("invalid_code", verify_code, unconfirmed_user, "reset_password", code)


def test_can_send_cooldown_and_hourly_cap(user, monkeypatch):
    assert can_send(user, "confirm_email") == 0
    issue_code(user, "confirm_email")
    assert 0 < can_send(user, "confirm_email") <= 60
    assert can_send(user, "reset_password") == 0

    start = timezone.now()
    for i in range(1, 5):
        monkeypatch.setattr(codes.timezone, "now", lambda i=i: start + timedelta(minutes=i * 2))
        issue_code(user, "confirm_email")
    monkeypatch.setattr(codes.timezone, "now", lambda: start + timedelta(minutes=10))
    assert EmailCode.objects.filter(user=user, purpose="confirm_email").count() == 5
    assert can_send(user, "confirm_email") > 0

    monkeypatch.setattr(codes.timezone, "now", lambda: start + timedelta(minutes=61))
    assert can_send(user, "confirm_email") == 0


def test_confirm_email_sent(user, mailoutbox):
    send_confirm_email(user, "123456")
    (message,) = mailoutbox
    assert "confirm" in message.subject.lower()
    assert "123456" in message.body
    assert message.to == [user.email]
    assert "123456" in message.alternatives[0][0]


def test_reset_password_sent(user, mailoutbox):
    send_reset_password(user, "654321")
    (message,) = mailoutbox
    assert "reset" in message.subject.lower()
    assert "654321" in message.body
    assert message.to == [user.email]


def test_deletion_scheduled_sent(user, mailoutbox):
    user.deletion_requested_at = timezone.now()
    user.deletion_due_at = timezone.now() + timedelta(days=30)
    user.save()
    send_deletion_scheduled(user)
    (message,) = mailoutbox
    assert "delet" in message.subject.lower()
    assert message.to == [user.email]
