from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.sessions import revoke, start_session

from .helpers import travel

pytestmark = pytest.mark.urls("accounts.tests.auth_urls")


def get(client, header=None):
    kwargs = {} if header is None else {"HTTP_AUTHORIZATION": header}
    return client.get(reverse("whoami"), **kwargs)


def test_valid_token(api_client, user):
    pair = start_session(user)
    resp = get(api_client, f"Bearer {pair.access}")
    assert resp.status_code == 200
    assert resp.json() == {"id": str(user.id), "sid": str(pair.session.id)}


def test_auth_client_fixture(auth_client, user):
    resp = auth_client.get(reverse("whoami"))
    assert resp.status_code == 200 and resp.json()["id"] == str(user.id)


def test_no_header_is_not_authenticated(api_client, db):
    resp = get(api_client)
    assert resp.status_code == 401
    assert resp.json()["code"] == "not_authenticated"
    assert resp["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("bad", ["", "garbage", "Bearer", "Bearer x.y.z", "Token abc"])
def test_malformed_header_is_401(api_client, user, bad):
    resp = get(api_client, bad)
    assert resp.status_code == 401
    assert resp.json()["code"] == ("not_authenticated" if bad == "" else "token_invalid")
    assert resp["WWW-Authenticate"] == "Bearer"


def test_extra_parts_rejected(api_client, user):
    pair = start_session(user)
    resp = get(api_client, f"Bearer {pair.access} extra")
    assert resp.status_code == 401 and resp.json()["code"] == "token_invalid"


def test_refresh_token_rejected_as_access(api_client, user):
    pair = start_session(user)
    resp = get(api_client, f"Bearer {pair.refresh}")
    assert resp.status_code == 401 and resp.json()["code"] == "token_invalid"


def test_expired_access_rejected(api_client, user, monkeypatch):
    # PyJWT checks exp against the real clock, so issue the token 16 minutes in the past.
    with monkeypatch.context() as m:
        travel(m, -timedelta(minutes=16))
        pair = start_session(user)
    resp = get(api_client, f"Bearer {pair.access}")
    assert resp.status_code == 401 and resp.json()["code"] == "token_invalid"


def test_revoked_session_cuts_access_immediately(api_client, user):
    pair = start_session(user)
    assert get(api_client, f"Bearer {pair.access}").status_code == 200
    revoke(pair.session, "sign_out")
    resp = get(api_client, f"Bearer {pair.access}")
    assert resp.status_code == 401 and resp.json()["code"] == "session_revoked"


def test_inactive_user_rejected(api_client, user):
    pair = start_session(user)
    user.is_active = False
    user.save()
    resp = get(api_client, f"Bearer {pair.access}")
    assert resp.status_code == 401 and resp.json()["code"] == "session_revoked"


def test_pending_deletion_user_rejected(api_client, user):
    pair = start_session(user)
    user.deletion_requested_at = timezone.now()
    user.save()
    resp = get(api_client, f"Bearer {pair.access}")
    assert resp.status_code == 401 and resp.json()["code"] == "session_revoked"
