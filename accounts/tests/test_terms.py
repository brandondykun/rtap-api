from datetime import date

import pytest
from django.db.models import ProtectedError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import TermsAcceptance, User
from accounts.terms import needs_terms, record_agreement
from conftest import PASSWORD
from core.models import LegalDocument

STRONG = "tr0ub4dor & horse battery"
TERMS = LegalDocument.Kind.TERMS
PRIVACY = LegalDocument.Kind.PRIVACY


def register(client, **overrides):
    body = {
        "email": "bob@x.com",
        "password": STRONG,
        "accepted_terms": True,
        "preferred_callsign": "ALPHA 1",
        **overrides,
    }
    return client.post(reverse("auth-register"), body, format="json")


def test_register_requires_accepted_terms(api_client, db):
    body = {"email": "bob@x.com", "password": STRONG}
    resp = api_client.post(reverse("auth-register"), body, format="json")
    assert resp.status_code == 400
    assert "accepted_terms" in resp.json()["fields"]
    resp = register(api_client, accepted_terms=False)
    assert resp.status_code == 400
    assert resp.json()["fields"]["accepted_terms"] == [
        "You need to agree to the Terms and Privacy Policy."
    ]
    assert not User.objects.filter(email="bob@x.com").exists()
    assert not TermsAcceptance.objects.exists()


def test_register_records_current_versions(api_client, db):
    newer = LegalDocument.objects.create(
        kind=TERMS, version=date(2027, 1, 5), title="Terms of use", body="New"
    )
    newer.publish()
    before = timezone.now()
    resp = register(api_client)
    after = timezone.now()
    assert resp.status_code == 201
    acceptance = TermsAcceptance.objects.get(user__email="bob@x.com")
    assert acceptance.terms == newer
    assert acceptance.privacy == LegalDocument.objects.current(PRIVACY)
    assert before <= acceptance.accepted_at <= after
    assert "terms" not in resp.json()["user"]


def test_versions_in_request_are_ignored(api_client, db):
    resp = register(api_client, terms_version="1999-01-01", privacy_version="1999-01-01")
    assert resp.status_code == 201
    acceptance = TermsAcceptance.objects.get()
    assert acceptance.terms == LegalDocument.objects.current(TERMS)
    assert acceptance.privacy == LegalDocument.objects.current(PRIVACY)


@pytest.mark.parametrize("kind", [TERMS, PRIVACY])
def test_register_without_published_terms_is_503(api_client, db, kind):
    # Nothing references the seeded rows yet, so they can be removed.
    LegalDocument.objects.filter(kind=kind).delete()
    resp = register(api_client)
    assert resp.status_code == 503
    assert resp.json()["code"] == "terms_unavailable"
    assert not User.objects.filter(email="bob@x.com").exists()


def test_acceptance_deleted_with_user(api_client, db):
    register(api_client)
    User.objects.get(email="bob@x.com").delete()
    assert not TermsAcceptance.objects.exists()
    assert LegalDocument.objects.current(TERMS) is not None


def test_accepted_version_cannot_be_deleted(api_client, db):
    register(api_client)
    acceptance = TermsAcceptance.objects.get()
    with pytest.raises(ProtectedError):
        # Bypasses the published-row guard on delete(), which would refuse first.
        LegalDocument.objects.filter(pk=acceptance.terms_id).delete()


def test_admin_user_page_shows_acceptances(api_client, db, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    register(api_client)
    admin = Client()
    admin.force_login(User.objects.create_superuser("admin@example.com", PASSWORD))
    resp = admin.get(
        reverse("admin:accounts_user_change", args=[User.objects.get(email="bob@x.com").pk])
    )
    assert resp.status_code == 200
    inlines = {i.opts.model: i for i in resp.context["inline_admin_formsets"]}
    inline = inlines[TermsAcceptance]
    assert len(inline.formset.forms) == 1
    assert not inline.has_add_permission and not inline.has_change_permission


def publish(kind, version):
    document = LegalDocument.objects.create(
        kind=kind, version=version, title=kind.label, body="Body"
    )
    document.publish()
    return document


@pytest.fixture
def published_pair(db):
    return publish(TERMS, date(2026, 12, 1)), publish(PRIVACY, date(2026, 12, 1))


def test_no_published_documents_needs_nothing(user):
    LegalDocument.objects.all().delete()
    assert needs_terms(user) is False


def test_an_account_with_no_agreement_needs_terms(user, published_pair):
    assert needs_terms(user) is True


def test_agreeing_to_the_current_pair_clears_it(user, published_pair):
    record_agreement(user, *published_pair)
    assert needs_terms(user) is False


def test_a_new_privacy_version_brings_it_back(user, published_pair):
    record_agreement(user, *published_pair)
    assert needs_terms(user) is False  # fills the cache with the current pair
    publish(PRIVACY, date(2027, 1, 1))  # must clear that cache
    assert needs_terms(user) is True


def test_me_reports_needs_terms(auth_client, published_pair):
    assert auth_client.get(reverse("me")).json()["needs_terms"] is True


def test_sign_up_records_the_pair_and_needs_nothing(api_client, published_pair):
    assert register(api_client).json()["user"]["needs_terms"] is False


def agree(client, terms, privacy):
    body = {"terms": str(terms.version), "privacy": str(privacy.version)}
    return client.post(reverse("me-agree-terms"), body, format="json")


def test_agree_records_the_current_pair(auth_client, user, published_pair):
    terms, privacy = published_pair
    resp = agree(auth_client, terms, privacy)
    assert resp.status_code == 200
    assert resp.json()["needs_terms"] is False
    acceptance = user.terms_acceptances.get()
    assert (acceptance.terms, acceptance.privacy) == (terms, privacy)


def test_agree_refuses_a_version_that_is_no_longer_current(auth_client, user, published_pair):
    terms, privacy = published_pair
    publish(TERMS, date(2027, 1, 1))
    resp = agree(auth_client, terms, privacy)
    assert resp.status_code == 409
    assert resp.json()["code"] == "terms_changed"
    assert resp.json()["data"] == {"terms": "2027-01-01", "privacy": "2026-12-01"}
    assert not user.terms_acceptances.exists()


def test_agree_with_nothing_published_is_503(auth_client, db):
    LegalDocument.objects.all().delete()
    body = {"terms": "2026-12-01", "privacy": "2026-12-01"}
    resp = auth_client.post(reverse("me-agree-terms"), body, format="json")
    assert resp.status_code == 503
    assert resp.json()["code"] == "terms_unavailable"


def test_agree_twice_keeps_one_row(auth_client, user, published_pair):
    assert agree(auth_client, *published_pair).status_code == 200
    assert agree(auth_client, *published_pair).status_code == 200
    assert user.terms_acceptances.count() == 1


def test_agree_needs_both_versions(auth_client, published_pair):
    resp = auth_client.post(reverse("me-agree-terms"), {"terms": "2026-12-01"}, format="json")
    assert resp.status_code == 400
    assert "privacy" in resp.json()["fields"]


def test_agree_needs_sign_in(api_client, published_pair):
    assert agree(api_client, *published_pair).status_code == 401


def test_an_unconfirmed_email_can_agree(unconfirmed_user, published_pair):
    from rest_framework.test import APIClient

    from accounts.sessions import start_session

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    assert agree(client, *published_pair).status_code == 200
