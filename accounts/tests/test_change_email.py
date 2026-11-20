from datetime import timedelta

from django.core import mail

from accounts.models import User
from accounts.tests.helpers import travel
from accounts.tests.test_confirm import bearer, post, register_and_resend, sent_code


def unconfirmed_client(api_client):
    bearer(api_client, register_and_resend(api_client)["tokens"]["access"])
    return api_client


def test_changes_email_and_sends_new_code(api_client, db, monkeypatch):
    unconfirmed_client(api_client)
    old_code = sent_code()
    travel(monkeypatch, timedelta(seconds=61))
    resp = post(api_client, "auth-change-email", {"email": "new@example.com"})
    assert resp.status_code == 200
    assert resp.data["email"] == "new@example.com"
    assert len(mail.outbox) == 2
    assert mail.outbox[-1].to == ["new@example.com"]
    new_code = sent_code()
    bad = post(api_client, "auth-confirm-email", {"code": old_code})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_code"
    assert post(api_client, "auth-confirm-email", {"code": new_code}).status_code == 200


def test_confirmed_account_refused(auth_client):
    resp = post(auth_client, "auth-change-email", {"email": "new@example.com"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "already_confirmed"


def test_email_taken(api_client, db, user):
    unconfirmed_client(api_client)
    resp = post(api_client, "auth-change-email", {"email": user.email})
    assert resp.status_code == 400
    assert resp.json()["code"] == "email_taken"
    assert resp.json()["detail"] == "An account with this email already exists."


def test_email_normalised(api_client, db, monkeypatch):
    unconfirmed_client(api_client)
    travel(monkeypatch, timedelta(seconds=61))
    resp = post(api_client, "auth-change-email", {"email": "  New@Example.COM "})
    assert resp.status_code == 200
    assert User.objects.filter(email="new@example.com").exists()


def test_too_soon_after_last_code(api_client, db):
    unconfirmed_client(api_client)
    resp = post(api_client, "auth-change-email", {"email": "new@example.com"})
    assert resp.status_code == 429
    assert 0 < resp.json()["data"]["retry_after"] <= 60
    assert User.objects.filter(email="bob@x.com").exists()


def test_requires_auth(api_client, db):
    assert post(api_client, "auth-change-email", {"email": "a@b.com"}).status_code == 401
