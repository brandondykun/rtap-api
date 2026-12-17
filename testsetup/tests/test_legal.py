from datetime import date, timedelta

import pytest
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.terms import needs_terms
from accounts.tests.helpers import agree_to_current, publish
from core.models import LegalDocument
from missions.tests.conftest import client_for, make_user

URL = "test-setup-legal"
ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"u1@x.dev"}))
TERMS = LegalDocument.Kind.TERMS
PRIVACY = LegalDocument.Kind.PRIVACY


def post(user, body):
    with TestCase.captureOnCommitCallbacks(execute=True):
        return client_for(user).post(reverse(URL), body, format="json")


@pytest.mark.django_db
@ON
def test_publishes_copy_with_later_version():
    user = make_user("u1@x.dev")
    old = LegalDocument.objects.current(TERMS)
    old_privacy = LegalDocument.objects.current(PRIVACY)
    response = post(user, {"kinds": ["terms"]})
    assert response.status_code == 201
    new = LegalDocument.objects.current(TERMS)
    assert new.pk != old.pk
    assert (new.title, new.body) == (old.title, old.body)
    assert new.version == max(timezone.localdate(), old.version + timedelta(days=1))
    assert response.json() == {"terms": new.version.isoformat()}
    assert LegalDocument.objects.current(PRIVACY).pk == old_privacy.pk


@pytest.mark.django_db
@ON
def test_both_kinds():
    user = make_user("u1@x.dev")
    response = post(user, {"kinds": ["terms", "privacy"]})
    assert response.status_code == 201
    assert set(response.json()) == {"terms", "privacy"}


@pytest.mark.django_db
@ON
def test_twice_same_day_increases():
    user = make_user("u1@x.dev")
    first = date.fromisoformat(post(user, {"kinds": ["terms"]}).json()["terms"])
    second = date.fromisoformat(post(user, {"kinds": ["terms"]}).json()["terms"])
    assert second == first + timedelta(days=1)


@pytest.mark.django_db
@ON
def test_other_users_now_behind():
    user = make_user("u1@x.dev")
    other = agree_to_current(make_user("u2@x.dev"))
    assert not needs_terms(other)
    post(user, {"kinds": ["terms"]})
    assert needs_terms(other)


@pytest.mark.django_db
@ON
def test_works_while_behind():
    user = make_user("u1@x.dev")
    publish(TERMS, LegalDocument.objects.current(TERMS).version + timedelta(days=1))
    assert needs_terms(user)
    assert post(user, {"kinds": ["terms"]}).status_code == 201


@pytest.mark.django_db
@ON
@pytest.mark.parametrize("kinds", [["eula"], [], ["terms", "terms"], "terms"])
def test_bad_kinds_are_400(kinds):
    user = make_user("u1@x.dev")
    assert post(user, {"kinds": kinds}).status_code == 400


@pytest.mark.django_db
@ON
def test_missing_kinds_is_400():
    assert post(make_user("u1@x.dev"), {}).status_code == 400
