from datetime import date

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import LEGAL_CACHE_KEY, LegalDocument

TERMS = LegalDocument.Kind.TERMS
PRIVACY = LegalDocument.Kind.PRIVACY


def draft(kind=TERMS, version=date(2027, 1, 5), **fields):
    return LegalDocument.objects.create(
        kind=kind, version=version, title="Terms of use", body="Body", **fields
    )


def test_seed_versions_exist(db):
    terms = LegalDocument.objects.current(TERMS)
    privacy = LegalDocument.objects.current(PRIVACY)
    assert terms.version == date(2026, 11, 11)
    assert privacy.version == date(2026, 11, 11)
    assert terms.published_at is not None
    assert privacy.published_at is not None
    assert "Training and simulation only" in terms.body
    assert "What stays on your phone" in privacy.body


def test_current_is_none_without_published(db):
    LegalDocument.objects.all().delete()
    assert LegalDocument.objects.current(TERMS) is None


def test_current_is_newest_published(db):
    newer = draft()
    assert LegalDocument.objects.current(TERMS).version == date(2026, 11, 11)
    newer.publish()
    assert LegalDocument.objects.current(TERMS) == newer
    assert LegalDocument.objects.current(PRIVACY).version == date(2026, 11, 11)


@pytest.mark.parametrize("version", [date(2026, 11, 11), date(2026, 1, 1)])
def test_publish_refuses_older_or_equal_version(db, version):
    # The seeded 2026-11-11 is published, so the equal date is a second draft of it.
    doc = LegalDocument(kind=TERMS, version=version, title="T", body="b")
    with pytest.raises(ValidationError):
        doc.publish()
    assert doc.published_at is None


def test_publish_refuses_twice(db):
    doc = draft()
    doc.publish()
    with pytest.raises(ValidationError):
        doc.publish()


def test_published_is_immutable(db):
    doc = LegalDocument.objects.current(TERMS)
    doc.body = "changed"
    with pytest.raises(ValidationError):
        doc.save()
    doc = LegalDocument.objects.current(TERMS)
    doc.title = "changed"
    with pytest.raises(ValidationError):
        doc.save()
    with pytest.raises(ValidationError):
        doc.delete()
    assert LegalDocument.objects.current(TERMS).body != "changed"


def test_draft_is_editable_and_deletable(db):
    doc = draft()
    doc.body = "Edited"
    doc.save()
    assert LegalDocument.objects.get(pk=doc.pk).body == "Edited"
    doc.delete()
    assert not LegalDocument.objects.filter(pk=doc.pk).exists()


def test_saving_clears_the_current_pair_cache_only_once_committed(
    db, django_capture_on_commit_callbacks
):
    cache.set(LEGAL_CACHE_KEY, "cached")
    doc = draft()
    with django_capture_on_commit_callbacks(execute=True):
        doc.publish()
        assert cache.get(LEGAL_CACHE_KEY) == "cached"  # a reader before the commit can't refill it
    assert cache.get(LEGAL_CACHE_KEY) is None


def test_deleting_clears_the_current_pair_cache_only_once_committed(
    db, django_capture_on_commit_callbacks
):
    doc = draft()
    cache.set(LEGAL_CACHE_KEY, "cached")
    with django_capture_on_commit_callbacks(execute=True):
        doc.delete()
        assert cache.get(LEGAL_CACHE_KEY) == "cached"
    assert cache.get(LEGAL_CACHE_KEY) is None


def test_publishing_saves_without_tripping_immutability(db):
    doc = draft()
    doc.publish()
    doc.refresh_from_db()
    assert doc.published_at is not None


def test_current_endpoint(api_client, db):
    resp = api_client.get(reverse("legal-current", args=["terms"]))
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"kind", "version", "title", "body", "published_at"}
    assert body["kind"] == "terms"
    assert body["version"] == "2026-11-11"
    assert body["title"] == "Terms of use"
    assert "Training and simulation only" in body["body"]


def test_current_follows_newest_published(api_client, db):
    draft().publish()
    assert (
        api_client.get(reverse("legal-current", args=["terms"])).json()["version"] == "2027-01-05"
    )
    assert (
        api_client.get(reverse("legal-current", args=["privacy"])).json()["version"] == "2026-11-11"
    )


def test_current_404_when_none_published(api_client, db):
    LegalDocument.objects.filter(kind=TERMS).delete()
    resp = api_client.get(reverse("legal-current", args=["terms"]))
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


def test_versions_list_newest_first_without_drafts_or_body(api_client, db):
    draft().publish()
    draft(version=date(2027, 6, 1))  # a draft
    resp = api_client.get(reverse("legal-versions", args=["terms"]))
    assert resp.status_code == 200
    items = resp.json()
    assert [i["version"] for i in items] == ["2027-01-05", "2026-11-11"]
    assert all(set(i) == {"kind", "version", "title", "published_at"} for i in items)


def test_given_version(api_client, db):
    resp = api_client.get(reverse("legal-version", args=["privacy", "2026-11-11"]))
    assert resp.status_code == 200
    assert resp.json()["kind"] == "privacy"
    assert resp.json()["body"]


def test_draft_and_unknown_version_404(api_client, db):
    draft()
    assert api_client.get(reverse("legal-version", args=["terms", "2027-01-05"])).status_code == 404
    assert api_client.get(reverse("legal-version", args=["terms", "1999-01-01"])).status_code == 404


def test_unknown_kind_404(api_client, db):
    for url in (
        "/api/v1/legal/cookies/",
        "/api/v1/legal/cookies/versions/",
        "/api/v1/legal/cookies/2026-11-11/",
    ):
        assert api_client.get(url).status_code == 404


def test_no_auth_needed_even_with_stale_header(api_client, db):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer stale")
    assert api_client.get(reverse("legal-current", args=["terms"])).status_code == 200
