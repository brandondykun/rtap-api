from datetime import timedelta

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts.models import Session, User
from accounts.tokens import decode
from conftest import PASSWORD

STRONG = "tr0ub4dor & horse battery"


def post(client, name, data=None, **extra):
    return client.post(reverse(name), data or {}, format="json", **extra)


def register(client, **overrides):
    body = {
        "email": "bob@x.com",
        "password": STRONG,
        "accepted_terms": True,
        "preferred_callsign": "ALPHA 1",
        **overrides,
    }
    return post(client, "auth-register", body)


def test_register(api_client, db):
    resp = register(api_client, email=" Bob@X.com ", preferred_callsign=" alpha 1 ")
    assert resp.status_code == 201
    body = resp.json()
    assert body["user"]["email"] == "bob@x.com"
    assert body["user"]["email_confirmed"] is False
    assert body["user"]["preferred_callsign"] == "ALPHA 1"
    assert len(body["user"]["public_id"]) == 9
    assert set(body["tokens"]) == {
        "access",
        "refresh",
        "access_expires_at",
        "refresh_expires_at",
    }
    assert decode(body["tokens"]["access"], "access")["email_confirmed"] is False
    assert len(mail.outbox) == 1
    assert User.objects.get().email == "bob@x.com"


def test_register_duplicate_other_case(api_client, db):
    assert register(api_client).status_code == 201
    resp = register(api_client, email="BOB@x.com")
    assert resp.status_code == 400
    assert resp.json()["code"] == "email_taken"


def test_register_pending_account(api_client, user):
    due = timezone.now() + timedelta(days=30)
    user.deletion_requested_at = timezone.now()
    user.deletion_due_at = due
    user.save()
    resp = register(api_client, email=user.email)
    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "account_pending_deletion"
    assert body["data"]["deletion_due_at"]


def test_register_weak_password(api_client, db):
    resp = register(api_client, password="12345678")
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid"
    assert "password" in resp.json()["fields"]
    assert not User.objects.exists()


def test_register_bad_callsign(api_client, db):
    resp = register(api_client, preferred_callsign="!!!")
    assert resp.status_code == 400
    assert "preferred_callsign" in resp.json()["fields"]


def test_register_requires_a_callsign(api_client, db):
    for body in ({}, {"preferred_callsign": ""}, {"preferred_callsign": "   "}):
        resp = post(
            api_client,
            "auth-register",
            {"email": "bob@x.com", "password": STRONG, "accepted_terms": True, **body},
        )
        assert resp.status_code == 400, body
        assert resp.json()["fields"]["preferred_callsign"] == [
            "Choose a callsign: it's what your team sees."
        ]
    assert not User.objects.exists()


def test_register_ignores_stale_authorization_header(api_client, db):
    resp = post(
        api_client,
        "auth-register",
        {
            "email": "bob@x.com",
            "password": STRONG,
            "accepted_terms": True,
            "preferred_callsign": "A",
        },
        HTTP_AUTHORIZATION="Bearer stale",
    )
    assert resp.status_code == 201


def test_login(api_client, user):
    assert user.last_login is None
    resp = post(
        api_client, "auth-login", {"email": f" {user.email.upper()} ", "password": PASSWORD}
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["id"] == str(user.id)
    assert resp.json()["tokens"]["access"]
    user.refresh_from_db()
    assert user.last_login is not None


def test_login_after_register_with_different_case(api_client, db):
    register(api_client, email=" Bob@X.com ")
    resp = post(api_client, "auth-login", {"email": "bob@x.com", "password": STRONG})
    assert resp.status_code == 200


def test_login_failures_are_indistinguishable(api_client, user):
    wrong = post(api_client, "auth-login", {"email": user.email, "password": "nope nope nope"})
    unknown = post(api_client, "auth-login", {"email": "who@x.com", "password": "nope nope nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.json()["code"] == "invalid_credentials"


def test_login_disabled(api_client, user):
    user.is_active = False
    user.save()
    resp = post(api_client, "auth-login", {"email": user.email, "password": PASSWORD})
    assert resp.status_code == 403
    assert resp.json()["code"] == "account_disabled"


def test_login_pending_deletion(api_client, user):
    user.deletion_requested_at = timezone.now()
    user.deletion_due_at = timezone.now() + timedelta(days=30)
    user.save()
    resp = post(api_client, "auth-login", {"email": user.email, "password": PASSWORD})
    assert resp.status_code == 403
    assert resp.json()["code"] == "account_pending_deletion"
    assert resp.json()["data"]["deletion_due_at"]


def test_login_missing_fields(api_client, db):
    resp = post(api_client, "auth-login", {})
    assert resp.status_code == 400
    assert set(resp.json()["fields"]) == {"email", "password"}


def test_login_throttle(api_client, user):
    body = {"email": user.email, "password": "nope nope nope"}
    for _ in range(10):
        assert post(api_client, "auth-login", body).status_code == 401
    resp = post(api_client, "auth-login", body)
    assert resp.status_code == 429
    assert resp.json()["code"] == "throttled"


def test_refresh(api_client, user):
    tokens = post(api_client, "auth-login", {"email": user.email, "password": PASSWORD}).json()[
        "tokens"
    ]
    resp = post(api_client, "auth-refresh", {"refresh": tokens["refresh"]})
    assert resp.status_code == 200
    assert set(resp.json()) == set(tokens)
    assert decode(resp.json()["access"], "access")


def test_refresh_garbage(api_client, db):
    resp = post(api_client, "auth-refresh", {"refresh": "garbage"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "token_invalid"


def test_logout(auth_client, user):
    resp = post(auth_client, "auth-logout")
    assert resp.status_code == 204
    session = Session.objects.get(user=user)
    assert session.revoke_reason == "sign_out"
    assert post(auth_client, "auth-logout").status_code == 401


def test_logout_requires_auth(api_client, db):
    assert post(api_client, "auth-logout").status_code == 401


def test_jwks(api_client, db):
    resp = api_client.get(reverse("auth-jwks"))
    assert resp.status_code == 200
    assert resp.json()["keys"][0]["kid"] == "rtap-1"


def _login_attempts(client, count, forwarded_for):
    body = {"email": "nobody@example.com", "password": "nope nope nope"}
    return [
        post(client, "auth-login", body, HTTP_X_FORWARDED_FOR=forwarded_for(i)).status_code
        for i in range(count)
    ]


def test_throttle_ignores_forwarded_for_without_proxy(api_client, db, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 0}
    statuses = _login_attempts(api_client, 11, lambda i: f"1.2.3.{i}")
    assert statuses[-1] == 429


def test_throttle_trusts_only_the_proxy_appended_address(api_client, db, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
    # The client varies the leading entries; the proxy-appended last one stays the same.
    statuses = _login_attempts(api_client, 11, lambda i: f"1.2.3.{i}, 10.0.0.1")
    assert statuses[-1] == 429
    # A different real client (different last entry) has its own budget.
    other = post(
        api_client,
        "auth-login",
        {"email": "nobody@example.com", "password": "nope nope nope"},
        HTTP_X_FORWARDED_FOR="1.2.3.0, 10.0.0.2",
    )
    assert other.status_code == 401


def test_num_proxies_is_configured(settings):
    # Unset means DRF keys anonymous throttles on the whole client-supplied header.
    assert isinstance(settings.REST_FRAMEWORK["NUM_PROXIES"], int)
