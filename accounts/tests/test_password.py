from datetime import timedelta

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts.models import EmailCode, Session
from accounts.sessions import start_session
from accounts.tests.test_confirm import sent_code
from conftest import PASSWORD

NEW = "tr0ub4dor & horse battery"


def post(client, name, data=None):
    return client.post(reverse(name), data or {}, format="json")


def forgot(client, email):
    return post(client, "auth-password-forgot", {"email": email})


def reset(client, email, code, password=NEW, **extra):
    return post(
        client,
        "auth-password-reset",
        {"email": email, "code": code, "new_password": password, **extra},
    )


def test_forgot_sends_code(api_client, user):
    assert forgot(api_client, user.email).status_code == 204
    assert len(mail.outbox) == 1
    assert len(sent_code()) == 6


def test_forgot_unknown_email(api_client, db):
    assert forgot(api_client, "nobody@x.com").status_code == 204
    assert mail.outbox == []


def test_forgot_disabled_user(api_client, user):
    user.is_active = False
    user.save()
    assert forgot(api_client, user.email).status_code == 204
    assert mail.outbox == []


def test_forgot_within_cooldown(api_client, user):
    forgot(api_client, user.email)
    assert forgot(api_client, user.email).status_code == 204
    assert len(mail.outbox) == 1


def test_forgot_pending_user_sends(api_client, user):
    user.deletion_requested_at = timezone.now()
    user.deletion_due_at = timezone.now() + timedelta(days=30)
    user.save()
    assert forgot(api_client, user.email).status_code == 204
    assert len(mail.outbox) == 1


def test_reset(api_client, user):
    old = start_session(user)
    forgot(api_client, user.email)
    resp = reset(api_client, user.email, sent_code(), device_label="phone")
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email"] == user.email
    assert body["tokens"]["access"]
    user.refresh_from_db()
    assert not user.check_password(PASSWORD)
    assert user.check_password(NEW)
    session = Session.objects.get(pk=old.session.pk)
    assert session.revoke_reason == Session.RevokeReason.PASSWORD_RESET
    assert Session.objects.filter(user=user, revoked_at__isnull=True).count() == 1


def test_reset_confirms_email(api_client, unconfirmed_user):
    forgot(api_client, unconfirmed_user.email)
    assert reset(api_client, unconfirmed_user.email, sent_code()).status_code == 200
    unconfirmed_user.refresh_from_db()
    assert unconfirmed_user.email_confirmed


def test_reset_restores_pending_user(api_client, user):
    user.deletion_requested_at = timezone.now()
    user.deletion_due_at = timezone.now() + timedelta(days=30)
    user.save()
    forgot(api_client, user.email)
    assert reset(api_client, user.email, sent_code()).status_code == 200
    user.refresh_from_db()
    assert user.deletion_due_at is None
    assert not user.pending_deletion


def test_reset_other_users_code(api_client, user, unconfirmed_user):
    forgot(api_client, user.email)
    resp = reset(api_client, unconfirmed_user.email, sent_code())
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_code"
    user.refresh_from_db()
    assert user.check_password(PASSWORD)


def test_reset_unknown_email(api_client, db):
    resp = reset(api_client, "nobody@x.com", "123456")
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_code"


def test_reset_disabled_user(api_client, user):
    forgot(api_client, user.email)
    code = sent_code()
    user.is_active = False
    user.save()
    resp = reset(api_client, user.email, code)
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_code"


def test_reset_weak_password_keeps_code(api_client, user):
    forgot(api_client, user.email)
    code = sent_code()
    resp = reset(api_client, user.email, code, password="12345678")
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid"
    assert "new_password" in resp.json()["fields"]
    assert reset(api_client, user.email, code).status_code == 200


def test_change_password(auth_client, user):
    other = start_session(user)
    resp = post(
        auth_client,
        "me-change-password",
        {"current_password": PASSWORD, "new_password": NEW},
    )
    assert resp.status_code == 204
    user.refresh_from_db()
    assert user.check_password(NEW)
    assert Session.objects.get(pk=other.session.pk).revoke_reason == "password_change"
    assert Session.objects.filter(user=user, revoked_at__isnull=True).count() == 1
    assert auth_client.get(reverse("me")).status_code == 200


def test_change_password_wrong_current(auth_client, user):
    resp = post(
        auth_client, "me-change-password", {"current_password": "nope", "new_password": NEW}
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "invalid"
    assert "current_password" in body["fields"]
    user.refresh_from_db()
    assert user.check_password(PASSWORD)


def test_change_password_weak(auth_client):
    resp = post(
        auth_client,
        "me-change-password",
        {"current_password": PASSWORD, "new_password": "12345678"},
    )
    assert resp.status_code == 400
    assert "new_password" in resp.json()["fields"]


def test_change_password_requires_auth(api_client, db):
    assert post(api_client, "me-change-password").status_code == 401


# transaction=True so a rollback of the attempt counter is not hidden by the test wrapper.
@pytest.mark.django_db(transaction=True)
def test_reset_wrong_code_counts_attempt(api_client, user):
    forgot(api_client, user.email)
    wrong = "000000" if sent_code() != "000000" else "111111"
    assert reset(api_client, user.email, wrong).status_code == 400
    assert EmailCode.objects.get(user=user, purpose="reset_password").attempts == 1


@pytest.mark.django_db(transaction=True)
def test_reset_locks_after_five_wrong_codes(api_client, user):
    forgot(api_client, user.email)
    code = sent_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        reset(api_client, user.email, wrong)
    resp = reset(api_client, user.email, code)
    assert resp.status_code == 400
    assert resp.json()["code"] == "too_many_attempts"


def test_reset_after_concurrent_purge(api_client, user, monkeypatch):
    from accounts import codes, lifecycle
    from accounts.models import User

    lifecycle.schedule_deletion(user)
    mail.outbox.clear()
    forgot(api_client, user.email)
    real_verify = codes.verify_code

    def verify_then_purge(target, *args):
        real_verify(target, *args)
        lifecycle.purge(User.objects.get(pk=target.pk))  # The purge job wins the race.

    monkeypatch.setattr(codes, "verify_code", verify_then_purge)
    resp = reset(api_client, user.email, sent_code())
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_code"
    assert not Session.objects.filter(user_id=user.pk).exists()


def test_change_password_path_matches_spec():
    assert reverse("me-change-password") == "/api/v1/me/change-password/"
