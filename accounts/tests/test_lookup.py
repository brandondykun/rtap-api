from django.urls import reverse

from accounts import lifecycle
from accounts.models import User
from accounts.sessions import start_session
from conftest import PASSWORD


def lookup(client, value):
    return client.get(reverse("user-lookup", args=[value]))


def target(**fields):
    return User.objects.create_user(
        "target@example.com", PASSWORD, preferred_callsign="K7Q", **fields
    )


def test_lookup_found(auth_client, db):
    t = target()
    key = t.public_id.replace("-", "").lower()
    for value in (key, f" {key} ", t.public_id, t.public_id.lower()):
        resp = lookup(auth_client, value)
        assert resp.status_code == 200
        assert resp.json() == {"public_id": t.public_id, "preferred_callsign": "K7Q"}
    assert "target@example.com" not in resp.content.decode()


def test_lookup_pending_or_inactive(auth_client, db):
    t = target()
    lifecycle.schedule_deletion(t)
    resp = lookup(auth_client, t.public_id)
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    lifecycle.restore(t)
    lifecycle.deactivate(t)
    assert lookup(auth_client, t.public_id).status_code == 404


def test_lookup_junk(auth_client, db):
    for value in ("0O1I-LLLL", "ABC", "x" * 50, "K7QM-4XRTT"):
        resp = lookup(auth_client, value)
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


def test_lookup_unconfirmed(api_client, unconfirmed_user):
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    resp = lookup(api_client, "K7QM-4XRT")
    assert resp.status_code == 403
    assert resp.json()["code"] == "email_not_confirmed"


def test_lookup_anonymous(api_client, db):
    assert lookup(api_client, "K7QM-4XRT").status_code == 401


def test_lookup_throttle(auth_client, db):
    for _ in range(30):
        assert lookup(auth_client, "K7QM-4XRT").status_code == 404
    resp = lookup(auth_client, "K7QM-4XRT")
    assert resp.status_code == 429
    assert resp.json()["code"] == "throttled"
