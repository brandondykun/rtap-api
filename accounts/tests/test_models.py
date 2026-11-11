from accounts import models
from accounts.identity import normalize_public_id
from accounts.models import RetiredPublicId, User


def test_create_user_normalizes_email_and_assigns_public_id(db):
    u = User.objects.create_user(" Bob@X.com ", "pw-123456789")
    assert u.email == "bob@x.com" and normalize_public_id(u.public_id) == u.public_id
    assert not u.email_confirmed and not u.pending_deletion


def test_public_id_skips_retired_ids(db, monkeypatch):
    RetiredPublicId.objects.create(public_id="AAAA-AAAA")
    ids = iter(["AAAA-AAAA", "BBBB-BBBB"])
    monkeypatch.setattr(models, "generate_public_id", lambda: next(ids))
    u = User.objects.create_user("a@x.com", "pw-123456789")
    assert u.public_id == "BBBB-BBBB"


def test_public_id_skips_existing_user_ids(db, monkeypatch):
    first = User.objects.create_user("a@x.com", "pw-123456789")
    ids = iter([first.public_id, "CCCC-CCCC"])
    monkeypatch.setattr(models, "generate_public_id", lambda: next(ids))
    assert User.objects.create_user("b@x.com", "pw-123456789").public_id == "CCCC-CCCC"


def test_public_id_is_stable_across_saves(db):
    u = User.objects.create_user("a@x.com", "pw-123456789")
    original = u.public_id
    u.save()
    assert User.objects.get(pk=u.pk).public_id == original


def test_create_superuser_is_confirmed_staff(db):
    u = User.objects.create_superuser("admin@x.com", "pw-123456789")
    assert u.is_staff and u.is_superuser and u.email_confirmed


def test_clean_lowercases_email(db):
    u = User(email=" Mixed@Case.COM ")
    u.clean()
    assert u.email == "mixed@case.com"
