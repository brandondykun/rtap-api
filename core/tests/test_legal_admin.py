from datetime import date

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import User
from conftest import PASSWORD
from core.models import LegalDocument


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin_client(db):
    client = Client()
    client.force_login(User.objects.create_superuser("admin@example.com", PASSWORD))
    return client


def change_url(doc):
    return reverse("admin:core_legaldocument_change", args=[doc.pk])


def draft():
    return LegalDocument.objects.create(
        kind="terms", version=date(2027, 1, 5), title="Terms of use", body="Draft body"
    )


def test_admin_published_is_read_only(admin_client):
    doc = LegalDocument.objects.current("terms")
    resp = admin_client.get(change_url(doc))
    assert resp.status_code == 200
    adminform = resp.context["adminform"]
    content = {"kind", "version", "title", "body"}
    # Every content field is shown read-only, and the form offers none of them to edit.
    assert content <= set(adminform.readonly_fields)
    editable = {name for name, field in adminform.form.fields.items() if not field.disabled}
    assert not content & editable
    assert not resp.context["has_delete_permission"]
    # A forced POST changes nothing and the delete page is refused.
    admin_client.post(change_url(doc), {"title": "x", "body": "x", "kind": "terms"})
    doc.refresh_from_db()
    assert doc.title == "Terms of use"
    resp = admin_client.post(
        reverse("admin:core_legaldocument_delete", args=[doc.pk]), {"post": "yes"}
    )
    assert resp.status_code == 403
    assert LegalDocument.objects.filter(pk=doc.pk).exists()


def test_admin_draft_is_editable_and_deletable(admin_client):
    doc = draft()
    resp = admin_client.get(change_url(doc))
    assert resp.context["has_delete_permission"]
    assert not resp.context["adminform"].form.fields["body"].disabled


def test_admin_publish_action(admin_client):
    doc = draft()
    resp = admin_client.post(
        reverse("admin:core_legaldocument_publish", args=[doc.pk]),
        {"_form_submitted": "on"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    doc.refresh_from_db()
    assert doc.published_at is not None
    assert LegalDocument.objects.current("terms") == doc


def test_admin_publish_refuses_an_older_version(admin_client):
    doc = LegalDocument.objects.create(
        kind="terms", version=date(2026, 1, 1), title="Terms of use", body="Old"
    )
    admin_client.post(
        reverse("admin:core_legaldocument_publish", args=[doc.pk]),
        {"_form_submitted": "on"},
        headers={"HX-Request": "true"},
    )
    doc.refresh_from_db()
    assert doc.published_at is None
