import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.utils import timezone

from accounts.models import Session, TermsAcceptance, User
from conftest import PASSWORD
from core.models import LegalDocument
from missions.dev import fill_seats
from missions.models import Mission
from missions.tests.conftest import make_mission
from subscriptions.models import Subscription
from subscriptions.tests.helpers import subscribe

pytestmark = pytest.mark.django_db
dev = override_settings(DEBUG=True)


def wipe():
    User.objects.all().delete()


@dev
def test_save_then_load_puts_accounts_back_as_they_were(tmp_path, user):
    file = tmp_path / "accounts.json"
    admin = User.objects.create_superuser("admin@example.com", PASSWORD)
    user.preferred_callsign = "VIPER"
    user.first_name, user.last_name, user.rank = "John", "Smith", "SGT"
    user.save()
    subscribe(user)
    session = Session.objects.create(user=user, device_label="iPhone", generation=3)
    TermsAcceptance.objects.create(
        user=user,
        terms=LegalDocument.objects.current("terms"),
        privacy=LegalDocument.objects.current("privacy"),
    )
    before = {u.pk: (u.email, u.public_id, u.email_confirmed_at) for u in User.objects.all()}

    call_command("dev_accounts", "save", "--file", str(file))
    wipe()
    assert not User.objects.exists()
    call_command("dev_accounts", "load", "--file", str(file))

    after = {u.pk: (u.email, u.public_id, u.email_confirmed_at) for u in User.objects.all()}
    assert after == before
    back = User.objects.get(pk=user.pk)
    assert back.preferred_callsign == "VIPER"
    assert (back.first_name, back.last_name, back.rank) == ("John", "Smith", "SGT")
    assert back.check_password(PASSWORD)
    assert User.objects.get(pk=admin.pk).is_superuser
    assert Subscription.objects.filter(user=back).count() == 1
    # Same session id and generation: a phone signed in before the wipe stays signed in.
    assert Session.objects.get(pk=session.pk).generation == 3
    assert TermsAcceptance.objects.filter(user=back).count() == 1


@dev
def test_load_relinks_terms_by_version_when_the_documents_have_new_ids(tmp_path, user):
    file = tmp_path / "accounts.json"
    terms = LegalDocument.objects.current("terms")
    privacy = LegalDocument.objects.current("privacy")
    TermsAcceptance.objects.create(user=user, terms=terms, privacy=privacy)
    call_command("dev_accounts", "save", "--file", str(file))
    wipe()
    # A fresh database seeds the same versions under new ids.
    for doc in (terms, privacy):
        LegalDocument.objects.filter(pk=doc.pk).update(published_at=None)
        LegalDocument.objects.filter(pk=doc.pk).delete()
        doc.pk = None
        doc.published_at = timezone.now()
        doc.save()
    call_command("dev_accounts", "load", "--file", str(file))
    agreed = TermsAcceptance.objects.get(user_id=user.pk)
    assert agreed.terms == LegalDocument.objects.current("terms")
    assert agreed.privacy == LegalDocument.objects.current("privacy")


@dev
def test_load_skips_accounts_already_here(tmp_path, user, capsys):
    file = tmp_path / "accounts.json"
    call_command("dev_accounts", "save", "--file", str(file))
    call_command("dev_accounts", "load", "--file", str(file))
    assert User.objects.count() == 1
    assert "Skipped 1 already here: user@example.com." in capsys.readouterr().out


@dev
def test_load_without_a_saved_file_says_to_save_first(tmp_path):
    with pytest.raises(CommandError, match="Run 'dev_accounts save' first"):
        call_command("dev_accounts", "load", "--file", str(tmp_path / "none.json"))


@override_settings(DEBUG=False)
def test_refuses_outside_local_development(tmp_path):
    with pytest.raises(CommandError, match="only runs in local development"):
        call_command("dev_accounts", "save", "--file", str(tmp_path / "a.json"))


@dev
def test_a_used_op_pass_comes_back_unlinked_and_placeholders_are_left_out(tmp_path, user):
    file = tmp_path / "accounts.json"
    mission = make_mission(user)
    fill_seats(mission, 3)
    Subscription.objects.create(
        user=user,
        kind=Subscription.Kind.OP_PASS,
        starts_at=timezone.now(),
        expires_at=timezone.now(),
        mission=mission,
    )
    call_command("dev_accounts", "save", "--file", str(file))
    Mission.objects.all().delete()
    wipe()
    call_command("dev_accounts", "load", "--file", str(file))
    (op_pass,) = Subscription.objects.filter(user_id=user.pk, kind=Subscription.Kind.OP_PASS)
    assert op_pass.mission_id is None
    assert list(User.objects.values_list("pk", flat=True)) == [user.pk]
