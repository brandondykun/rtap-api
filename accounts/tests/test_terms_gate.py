from datetime import date

import jwt
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import keys
from accounts.models import User
from accounts.sessions import start_session
from accounts.terms import current_versions, record_agreement
from accounts.tests.helpers import publish
from conftest import PASSWORD
from core.models import LegalDocument

TERMS_NEEDED_DETAIL = (
    "Your account needs to agree to the current Terms and Privacy Policy."
    " Open RTAP and agree to them, then try again."
)


def client_for(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(user).access}")
    return client


def is_terms_needed(resp):
    return resp.status_code == 403 and resp.json().get("code") == "terms_needed"


def test_a_behind_account_is_refused_everywhere(auth_client, published_pair):
    resp = auth_client.post(reverse("sync-token"))
    assert resp.status_code == 403
    assert resp.json()["code"] == "terms_needed"
    assert resp.json()["detail"] == TERMS_NEEDED_DETAIL
    assert "WWW-Authenticate" not in resp
    assert is_terms_needed(auth_client.get(reverse("my-invites")))
    resp = auth_client.patch(reverse("me"), {"preferred_callsign": "X"}, format="json")
    assert is_terms_needed(resp)
    assert is_terms_needed(auth_client.post(reverse("auth-confirm-email-resend")))


def test_a_behind_account_can_still_read_me_agree_sign_out_and_delete(
    auth_client, user, published_pair
):
    resp = auth_client.get(reverse("me"))
    assert resp.status_code == 200
    assert resp.json()["needs_terms"] is True

    terms, privacy = published_pair
    body = {"terms": str(terms.version), "privacy": str(privacy.version)}
    assert auth_client.post(reverse("me-agree-terms"), body, format="json").status_code == 200
    assert not is_terms_needed(auth_client.post(reverse("sync-token")))

    publish(LegalDocument.Kind.TERMS, date(2027, 1, 1))  # behind again
    resp = client_for(user).post(reverse("me-delete"), {"password": "wrong"}, format="json")
    assert resp.status_code == 400
    assert "password" in resp.json()["fields"]
    assert client_for(user).post(reverse("auth-logout")).status_code == 204


def test_a_behind_account_can_refresh_its_session(api_client, user, published_pair):
    refresh = start_session(user).refresh
    resp = api_client.post(reverse("auth-refresh"), {"refresh": refresh}, format="json")
    assert resp.status_code == 200


def test_an_admin_made_account_is_behind(api_client, db):
    User.objects.create_user("review@x.com", PASSWORD, email_confirmed_at=timezone.now())
    body = {"email": "review@x.com", "password": PASSWORD}
    access = api_client.post(reverse("auth-login"), body, format="json").json()["tokens"]["access"]
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    assert is_terms_needed(api_client.post(reverse("sync-token")))


def test_an_account_that_agreed_is_not_refused(auth_client, user, published_pair):
    record_agreement(user, *published_pair)
    assert auth_client.get(reverse("my-invites")).status_code == 200


def test_nothing_published_refuses_nothing(auth_client, user):
    user.terms_acceptances.all().delete()
    LegalDocument.objects.all().delete()
    assert not is_terms_needed(auth_client.post(reverse("sync-token")))
    assert auth_client.get(reverse("my-invites")).status_code == 200


def test_legal_documents_open_with_a_behind_accounts_header(auth_client, published_pair):
    assert auth_client.get(reverse("legal-current", args=["terms"])).status_code == 200


def test_nothing_published_is_cached_until_a_first_publish(user, db, django_assert_num_queries):
    user.terms_acceptances.all().delete()
    LegalDocument.objects.all().delete()
    assert current_versions() is None
    with django_assert_num_queries(0):
        assert current_versions() is None
    terms = publish(LegalDocument.Kind.TERMS, date(2026, 12, 1))
    assert current_versions() is None  # Privacy still missing
    privacy = publish(LegalDocument.Kind.PRIVACY, date(2026, 12, 1))
    assert current_versions() == (terms, privacy)


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_a_sync_pass_given_before_a_new_version_lasts_its_five_minutes(user, db):
    # Release checks: Sync pass and live connection while behind. The sync service checks the
    # pass, not this server, so one given while the account was up to date stays good until it
    # expires; only a new one is refused.
    record_agreement(user, *current_versions())
    client = client_for(user)
    given = client.post(reverse("sync-token"))
    assert given.status_code == 200
    publish(LegalDocument.Kind.TERMS, date(2026, 12, 1))
    claims = jwt.decode(
        given.json()["token"],
        keys.signing_key()[1].public_key(),
        algorithms=["RS256"],
        audience="rtap-sync",
    )
    assert claims["exp"] - claims["iat"] == 300
    assert claims["exp"] > timezone.now().timestamp()
    assert set(claims) == {
        "sub",
        "typ",
        "iat",
        "exp",
        "iss",
        "aud",
    }  # nothing about the Terms in it
    assert is_terms_needed(client.post(reverse("sync-token")))
    record_agreement(user, *current_versions())
    assert client.post(reverse("sync-token")).status_code == 200
