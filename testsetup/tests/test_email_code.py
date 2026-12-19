import re

import pytest
from django.test import override_settings
from django.urls import reverse

from accounts.codes import can_send, issue_code, verify_code
from accounts.models import EmailCode
from core.exceptions import ApiError
from missions.tests.conftest import client_for, make_user
from testsetup.services import publish_next

URL = "test-setup-email-code"
ON = override_settings(
    TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev", "t2@x.dev", "t4@x.dev"}),
    TEST_SETUP_THROWAWAY=frozenset({"t4@x.dev"}),
)
CONFIRM = "confirm_email"
RESET = "reset_password"


@pytest.fixture
def caller():
    return make_user("t1@x.dev")


@pytest.fixture
def t4():
    return make_user("t4@x.dev", confirmed=False)


def swap(caller, purpose=CONFIRM, email="t4@x.dev"):
    return client_for(caller).post(
        reverse(URL), {"email": email, "purpose": purpose}, format="json"
    )


def row(user, purpose):
    return EmailCode.objects.filter(user=user, purpose=purpose, used_at__isnull=True).get()


@pytest.mark.django_db
@ON
def test_swapped_code_verifies(caller, t4):
    issue_code(t4, CONFIRM)
    res = swap(caller)
    assert res.status_code == 200
    code = res.json()["code"]
    assert re.fullmatch(r"\d{6}", code)
    verify_code(t4, CONFIRM, code)


@pytest.mark.django_db
@ON
def test_emailed_code_stops_working(caller, t4):
    old = issue_code(t4, CONFIRM)
    code = swap(caller).json()["code"]
    while code == old:
        code = swap(caller).json()["code"]
    with pytest.raises(ApiError):
        verify_code(t4, CONFIRM, old)


@pytest.mark.django_db
@ON
def test_no_new_row_and_limits_unchanged(caller, t4):
    issue_code(t4, CONFIRM)
    before = row(t4, CONFIRM)
    wait = can_send(t4, CONFIRM)
    swap(caller)
    after = row(t4, CONFIRM)
    assert EmailCode.objects.filter(user=t4).count() == 1
    assert (after.pk, after.expires_at, after.attempts, after.created_at) == (
        before.pk,
        before.expires_at,
        before.attempts,
        before.created_at,
    )
    assert can_send(t4, CONFIRM) == wait


@pytest.mark.django_db
@ON
def test_swaps_only_the_newest(caller, t4):
    issue_code(t4, CONFIRM)
    issue_code(t4, CONFIRM)
    cancelled = EmailCode.objects.get(user=t4, purpose=CONFIRM, used_at__isnull=False)
    hash_before = cancelled.code_hash
    code = swap(caller).json()["code"]
    cancelled.refresh_from_db()
    assert cancelled.code_hash == hash_before
    verify_code(t4, CONFIRM, code)


@pytest.mark.django_db
@ON
def test_other_purpose_untouched(caller, t4):
    issue_code(t4, CONFIRM)
    issue_code(t4, RESET)
    reset_hash = row(t4, RESET).code_hash
    swap(caller, CONFIRM)
    assert row(t4, RESET).code_hash == reset_hash


@pytest.mark.django_db
@ON
def test_no_unused_code_404(caller, t4):
    assert swap(caller).status_code == 404


@pytest.mark.django_db
@ON
def test_unknown_account_404(caller):
    assert swap(caller).status_code == 404


@pytest.mark.django_db
@ON
def test_target_not_listed_or_self_404(caller, t4):
    issue_code(caller, RESET)
    assert swap(caller, RESET, email="t1@x.dev").status_code == 404
    assert swap(caller, email="other@x.dev").status_code == 404


@pytest.mark.django_db
@ON
def test_bad_purpose_400(caller, t4):
    assert swap(caller, "other").status_code == 400


@pytest.mark.django_db
@ON
def test_works_while_caller_behind(caller, t4):
    issue_code(t4, CONFIRM)
    publish_next(["terms"])
    assert swap(caller).status_code == 200


@pytest.mark.django_db
@ON
def test_listed_account_not_throwaway_404(caller):
    """Only the throwaway accounts' codes are swapped: users 1-3 keep the codes they were emailed."""
    t2 = make_user("t2@x.dev")
    old = issue_code(t2, RESET)
    assert swap(caller, RESET, email="t2@x.dev").status_code == 404
    verify_code(t2, RESET, old)
