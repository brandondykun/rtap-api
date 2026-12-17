import pytest
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from config.test_setup import parse_accounts, validate
from missions.tests.conftest import client_for, make_user

NAMES = ["test-setup-missions", "test-setup-reset", "test-setup-legal"]


def test_parse_accounts_ignores_case_and_spaces():
    assert parse_accounts(" Support+Test@X.dev , ,b@y.dev") == frozenset(
        {"support+test@x.dev", "b@y.dev"}
    )


def test_validate_refuses_empty_list_when_on():
    with pytest.raises(RuntimeError):
        validate(True, frozenset(), "staging")


def test_validate_refuses_production():
    with pytest.raises(RuntimeError):
        validate(True, frozenset({"a@b.dev"}), "production")


def test_validate_allows_on_in_staging_with_accounts():
    validate(True, frozenset({"a@b.dev"}), "staging")


def test_validate_allows_off_anywhere():
    validate(False, frozenset(), "production")


@override_settings(TEST_SETUP_ENABLED=False, TEST_SETUP_ACCOUNTS=frozenset({"t@x.dev"}))
@pytest.mark.parametrize("name", NAMES)
def test_off_is_404_even_unauthenticated(name):
    assert APIClient().post(reverse(name), {}, format="json").status_code == 404


@override_settings(TEST_SETUP_ENABLED=False, TEST_SETUP_ACCOUNTS=frozenset({"t@x.dev"}))
@pytest.mark.django_db
@pytest.mark.parametrize("name", NAMES)
def test_off_is_404_even_with_a_bad_token(name):
    client = APIClient(HTTP_AUTHORIZATION="Bearer garbage")
    assert client.post(reverse(name), {}, format="json").status_code == 404


@pytest.mark.django_db
@override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t@x.dev"}))
@pytest.mark.parametrize("name", NAMES)
def test_account_not_listed_is_404(name):
    other = make_user("other@x.dev")
    assert client_for(other).post(reverse(name), {}, format="json").status_code == 404


@pytest.mark.django_db
@override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t@x.dev"}))
def test_listed_account_matches_case_insensitively():
    user = make_user("T@X.dev")
    resp = client_for(user).post(reverse("test-setup-reset"), {}, format="json")
    assert resp.status_code == 204


@pytest.mark.django_db
def test_endpoints_hidden_from_schema():
    body = APIClient().get(reverse("schema")).content.decode()
    assert "test-setup" not in body
