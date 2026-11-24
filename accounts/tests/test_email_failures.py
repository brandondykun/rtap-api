"""A failing mail server never turns a saved change into a 500, and never leaks anything."""

from smtplib import SMTPException

import pytest
from django.core.mail.backends.base import BaseEmailBackend
from django.urls import reverse
from rest_framework.test import APIClient

from accounts import lifecycle
from accounts.models import EmailCode, User
from accounts.sessions import start_session
from conftest import PASSWORD


class FailingBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        raise SMTPException("mail server down")


def use_failing_mail(settings):
    settings.MAILERS = {"default": {"BACKEND": "accounts.tests.test_email_failures.FailingBackend"}}


@pytest.fixture(autouse=True)
def failing_mail(settings):
    use_failing_mail(settings)


def assert_logged_failure(caplog):
    failure = next(r for r in caplog.records if r.levelname == "ERROR")
    assert failure.name == "accounts"
    assert isinstance(failure.exc_info[1], SMTPException)


def test_register_still_creates_account(api_client, db, caplog):
    resp = api_client.post(
        reverse("auth-register"),
        {
            "email": "new@example.com",
            "password": PASSWORD,
            "accepted_terms": True,
            "preferred_callsign": "ALPHA 1",
        },
        format="json",
    )
    assert resp.status_code == 201
    assert resp.json()["tokens"]["access"]
    assert User.objects.filter(email="new@example.com").exists()
    assert_logged_failure(caplog)


def test_forgot_is_204_and_indistinguishable(api_client, user, caplog):
    known = api_client.post(reverse("auth-password-forgot"), {"email": user.email}, format="json")
    unknown = api_client.post(
        reverse("auth-password-forgot"), {"email": "nobody@example.com"}, format="json"
    )
    assert known.status_code == unknown.status_code == 204
    assert known.content == unknown.content == b""
    assert_logged_failure(caplog)


def test_resend_confirmation_is_204(unconfirmed_user, caplog):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    resp = client.post(reverse("auth-confirm-email-resend"))
    assert resp.status_code == 204
    assert EmailCode.objects.filter(user=unconfirmed_user, purpose="confirm_email").exists()
    assert_logged_failure(caplog)


def test_schedule_deletion_still_schedules(auth_client, user, caplog):
    resp = auth_client.post(reverse("me-delete"), {"password": PASSWORD}, format="json")
    assert resp.status_code == 204
    user.refresh_from_db()
    assert user.pending_deletion
    assert_logged_failure(caplog)


def test_lifecycle_schedule_deletion_does_not_raise(user, caplog):
    lifecycle.schedule_deletion(user)
    user.refresh_from_db()
    assert user.pending_deletion
