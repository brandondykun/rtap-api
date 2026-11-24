import re

from django.core import mail
from django.urls import reverse

from accounts.tokens import decode


def post(client, name, data=None):
    return client.post(reverse(name), data or {}, format="json")


def sent_code():
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


def register_and_resend(api_client):
    body = {
        "email": "bob@x.com",
        "password": "tr0ub4dor & horse battery",
        "accepted_terms": True,
        "preferred_callsign": "ALPHA 1",
    }
    return api_client.post(reverse("auth-register"), body, format="json").json()


def bearer(client, access):
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")


def test_confirm_email(api_client, db):
    tokens = register_and_resend(api_client)["tokens"]
    bearer(api_client, tokens["access"])
    resp = post(api_client, "auth-confirm-email", {"code": sent_code()})
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email_confirmed"] is True
    assert decode(body["tokens"]["access"], "access")["email_confirmed"] is True


def test_confirm_wrong_code(api_client, db):
    bearer(api_client, register_and_resend(api_client)["tokens"]["access"])
    wrong = "000000" if sent_code() != "000000" else "111111"
    resp = post(api_client, "auth-confirm-email", {"code": wrong})
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_code"


def test_confirm_already_confirmed(auth_client):
    resp = post(auth_client, "auth-confirm-email", {"code": "123456"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "already_confirmed"


def test_confirm_requires_auth(api_client, db):
    assert post(api_client, "auth-confirm-email", {"code": "123456"}).status_code == 401


def test_resend(api_client, db, monkeypatch):
    from datetime import timedelta

    from accounts.tests.helpers import travel

    bearer(api_client, register_and_resend(api_client)["tokens"]["access"])
    assert len(mail.outbox) == 1
    resp = post(api_client, "auth-confirm-email-resend")
    assert resp.status_code == 429
    assert resp.json()["code"] == "throttled"
    assert 0 < resp.json()["data"]["retry_after"] <= 60
    travel(monkeypatch, timedelta(seconds=61))
    resp = post(api_client, "auth-confirm-email-resend")
    assert resp.status_code == 204
    assert len(mail.outbox) == 2


def test_resend_sends_usable_code(api_client, db, monkeypatch):
    from datetime import timedelta

    from accounts.tests.helpers import travel

    bearer(api_client, register_and_resend(api_client)["tokens"]["access"])
    travel(monkeypatch, timedelta(seconds=61))
    post(api_client, "auth-confirm-email-resend")
    resp = post(api_client, "auth-confirm-email", {"code": sent_code()})
    assert resp.status_code == 200


def test_resend_confirmed(auth_client):
    resp = post(auth_client, "auth-confirm-email-resend")
    assert resp.status_code == 400
    assert resp.json()["code"] == "already_confirmed"
