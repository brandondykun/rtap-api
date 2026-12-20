import pytest
from django.test import override_settings
from django.urls import reverse

from accounts.lifecycle import schedule_deletion
from accounts.models import RetiredPublicId, Session, User
from accounts.terms import needs_terms
from missions.models import MissionMember
from missions.tests.conftest import client_for, make_mission, make_user
from testsetup.services import publish_next

URL = "test-setup-accounts"
ON = override_settings(
    TEST_SETUP_ENABLED=True,
    TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev", "t2@x.dev", "t4@x.dev"}),
    TEST_SETUP_THROWAWAY=frozenset({"t4@x.dev"}),
)
PASSWORD = "Pw-12345678!"


def post(caller, body):
    return client_for(caller).post(reverse(URL), body, format="json")


def delete(caller, email):
    return client_for(caller).delete(f"{reverse(URL)}?email={email}")


@pytest.fixture
def caller():
    return make_user("t1@x.dev")


@pytest.mark.django_db
@ON
def test_fresh_creates_confirmed_account_agreed_to_terms(caller):
    res = post(caller, {"email": "t4@x.dev", "password": PASSWORD})
    assert res.status_code == 201
    user = User.objects.get(email="t4@x.dev")
    assert user.check_password(PASSWORD)
    assert user.email_confirmed
    assert not needs_terms(user)
    assert user.preferred_callsign == "MAESTRO 4"
    assert res.json() == {"public_id": user.public_id}


@pytest.mark.django_db
@ON
def test_fresh_unconfirmed(caller):
    assert (
        post(caller, {"email": "t4@x.dev", "password": PASSWORD, "confirmed": False}).status_code
        == 201
    )
    assert User.objects.get(email="t4@x.dev").email_confirmed_at is None


@pytest.mark.django_db
@ON
def test_fresh_without_the_terms(caller):
    res = post(caller, {"email": "t4@x.dev", "password": PASSWORD, "agreed": False})
    assert res.status_code == 201
    assert needs_terms(User.objects.get(email="t4@x.dev"))


@pytest.mark.django_db
@ON
def test_fresh_replaces_existing(caller):
    old = make_user("t4@x.dev")
    mission = make_mission(old)
    client_for(old)  # a session
    assert post(caller, {"email": "t4@x.dev", "password": PASSWORD}).status_code == 201
    new = User.objects.get(email="t4@x.dev")
    assert new.pk != old.pk
    assert RetiredPublicId.objects.filter(public_id=old.public_id).exists()
    assert not Session.objects.filter(user_id=old.pk).exists()
    assert not MissionMember.objects.filter(mission=mission, user_id=old.pk).exists()


@pytest.mark.django_db
@ON
def test_fresh_replaces_account_pending_deletion(caller):
    old = make_user("t4@x.dev")
    schedule_deletion(old)
    assert post(caller, {"email": "t4@x.dev", "password": PASSWORD}).status_code == 201
    assert User.objects.get(email="t4@x.dev").deletion_due_at is None


@pytest.mark.django_db
@ON
def test_purge_removes_and_is_idempotent(caller):
    make_user("t4@x.dev")
    assert delete(caller, "t4@x.dev").status_code == 204
    assert not User.objects.filter(email="t4@x.dev").exists()
    assert delete(caller, "t4@x.dev").status_code == 204


@pytest.mark.django_db
@ON
def test_target_not_listed_404(caller):
    assert post(caller, {"email": "other@x.dev", "password": PASSWORD}).status_code == 404
    assert not User.objects.filter(email="other@x.dev").exists()


@pytest.mark.django_db
@ON
def test_target_self_404(caller):
    assert post(caller, {"email": "t1@x.dev", "password": PASSWORD}).status_code == 404
    assert delete(caller, "t1@x.dev").status_code == 404
    assert User.objects.filter(pk=caller.pk).exists()


@pytest.mark.django_db
@ON
def test_target_email_case_insensitive(caller):
    assert post(caller, {"email": "T4@X.dev", "password": PASSWORD}).status_code == 201
    assert User.objects.filter(email="t4@x.dev").exists()


@pytest.mark.django_db
@ON
def test_password_required(caller):
    assert post(caller, {"email": "t4@x.dev"}).status_code == 400


@pytest.mark.django_db
@ON
def test_purge_needs_email(caller):
    assert client_for(caller).delete(reverse(URL)).status_code == 400


@pytest.mark.django_db
@ON
def test_fresh_with_callsign(caller):
    body = {"email": "t4@x.dev", "password": PASSWORD, "callsign": "VIPER 4"}
    assert post(caller, body).status_code == 201
    assert User.objects.get(email="t4@x.dev").preferred_callsign == "VIPER 4"


@pytest.mark.django_db
@ON
def test_works_while_caller_behind(caller):
    publish_next(["terms"])
    assert post(caller, {"email": "t4@x.dev", "password": PASSWORD}).status_code == 201
    assert delete(caller, "t4@x.dev").status_code == 204


@pytest.mark.django_db
@ON
def test_fresh_refuses_listed_account_not_throwaway(caller):
    """Users 1-3 are long-lived: a flow's typo must not wipe one."""
    kept = make_user("t2@x.dev")
    assert post(caller, {"email": "t2@x.dev", "password": PASSWORD}).status_code == 404
    assert User.objects.filter(pk=kept.pk).exists()


@pytest.mark.django_db
@ON
def test_purge_refuses_listed_account_not_throwaway(caller):
    kept = make_user("t2@x.dev")
    assert delete(caller, "t2@x.dev").status_code == 404
    assert User.objects.filter(pk=kept.pk).exists()
