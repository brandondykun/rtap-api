from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from accounts import lifecycle
from accounts.models import EmailCode, RetiredPublicId, Session, User
from accounts.sessions import start_session
from conftest import PASSWORD


def post(client, name, data=None):
    return client.post(reverse(name), data or {}, format="json")


def delete_account(client, password=PASSWORD):
    return post(client, "me-delete", {"password": password})


def restore(client, email, password=PASSWORD, **extra):
    return post(client, "auth-restore", {"email": email, "password": password, **extra})


def test_delete_account(auth_client, user):
    before = timezone.now()
    assert delete_account(auth_client).status_code == 204
    user.refresh_from_db()
    assert user.pending_deletion
    assert (
        before + timedelta(days=30) <= user.deletion_due_at <= timezone.now() + timedelta(days=30)
    )
    assert not Session.objects.filter(user=user, revoked_at__isnull=True).exists()
    assert Session.objects.filter(user=user, revoke_reason="deletion").exists()
    assert len(mail.outbox) == 1
    resp = auth_client.get(reverse("me"))
    assert resp.status_code == 401
    assert resp.json()["code"] == "session_revoked"


def test_delete_account_wrong_password(auth_client, user):
    resp = delete_account(auth_client, "wrong password")
    assert resp.status_code == 400
    assert "password" in resp.json()["fields"]
    user.refresh_from_db()
    assert not user.pending_deletion
    assert mail.outbox == []


def test_restore(api_client, user):
    lifecycle.schedule_deletion(user)
    resp = restore(api_client, user.email, device_label="phone")
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email"] == user.email
    assert body["tokens"]["access"]
    user.refresh_from_db()
    assert user.deletion_requested_at is None
    assert user.deletion_due_at is None
    assert Session.objects.filter(user=user, revoked_at__isnull=True).count() == 1


def test_restore_not_pending(api_client, user):
    resp = restore(api_client, user.email)
    assert resp.status_code == 400
    assert resp.json()["code"] == "not_pending_deletion"


def test_restore_wrong_password(api_client, user):
    lifecycle.schedule_deletion(user)
    resp = restore(api_client, user.email, "wrong password")
    assert resp.status_code == 401
    assert resp.json()["code"] == "invalid_credentials"
    user.refresh_from_db()
    assert user.pending_deletion


def test_restore_inactive(api_client, user):
    lifecycle.schedule_deletion(user)
    user.is_active = False
    user.save()
    resp = restore(api_client, user.email)
    assert resp.status_code == 403
    assert resp.json()["code"] == "account_disabled"


def test_purge_due_deletes_only_past_due(db):
    now = timezone.now()
    old = User.objects.create_user("old@example.com", PASSWORD)
    soon = User.objects.create_user("soon@example.com", PASSWORD)
    plain = User.objects.create_user("plain@example.com", PASSWORD)
    old.deletion_requested_at = now - timedelta(days=31)
    old.deletion_due_at = now - timedelta(days=1)
    old.save()
    soon.deletion_requested_at = now
    soon.deletion_due_at = now + timedelta(days=29)
    soon.save()
    start_session(old)
    EmailCode.objects.create(
        user=old, purpose="confirm_email", code_hash="x", expires_at=now + timedelta(minutes=5)
    )
    old_pid = old.public_id

    assert lifecycle.purge_due() == 1
    assert not User.objects.filter(pk=old.pk).exists()
    assert User.objects.filter(pk__in=[soon.pk, plain.pk]).count() == 2
    assert not Session.objects.filter(user_id=old.pk).exists()
    assert not EmailCode.objects.filter(user_id=old.pk).exists()
    assert RetiredPublicId.objects.filter(public_id=old_pid).exists()
    assert User.objects.create_user("old@example.com", PASSWORD).public_id != old_pid


def test_purge_due_boundary_and_explicit_now(db):
    now = timezone.now()
    user = User.objects.create_user("edge@example.com", PASSWORD)
    user.deletion_requested_at = now
    user.deletion_due_at = now
    user.save()
    assert lifecycle.purge_due(now=now - timedelta(seconds=1)) == 0
    assert lifecycle.purge_due(now=now) == 1


def test_purge_command(db):
    user = User.objects.create_user("gone@example.com", PASSWORD)
    user.deletion_requested_at = timezone.now() - timedelta(days=31)
    user.deletion_due_at = timezone.now() - timedelta(days=1)
    user.save()
    out = StringIO()
    call_command("purge_deleted_accounts", stdout=out)
    assert "Purged 1 accounts." in out.getvalue()


def test_deactivate_revokes_sessions(user):
    start_session(user)
    lifecycle.deactivate(user)
    user.refresh_from_db()
    assert not user.is_active
    assert not Session.objects.filter(user=user, revoked_at__isnull=True).exists()
    assert Session.objects.filter(user=user, revoke_reason="deactivated").exists()
    lifecycle.reactivate(user)
    user.refresh_from_db()
    assert user.is_active


def _past_due(email):
    user = User.objects.create_user(email, PASSWORD)
    user.deletion_requested_at = timezone.now() - timedelta(days=31)
    user.deletion_due_at = timezone.now() - timedelta(days=1)
    user.save()
    return user


def test_purge_due_skips_user_restored_after_selection(db, monkeypatch):
    user = _past_due("race@example.com")
    real_purge = lifecycle.purge

    def restore_then_purge(candidate, **kwargs):
        # A restore commits between purge_due's query and the purge of this row.
        lifecycle.restore(User.objects.get(pk=candidate.pk))
        return real_purge(candidate, **kwargs)

    monkeypatch.setattr(lifecycle, "purge", restore_then_purge)
    assert lifecycle.purge_due() == 0
    user.refresh_from_db()
    assert not user.pending_deletion
    assert not RetiredPublicId.objects.filter(public_id=user.public_id).exists()


def test_purge_due_continues_after_a_failing_purge(db, monkeypatch, caplog):
    bad = _past_due("bad@example.com")
    good = _past_due("good@example.com")
    real_purge = lifecycle.purge

    def flaky_purge(candidate, **kwargs):
        if candidate.pk == bad.pk:
            raise RuntimeError("boom")
        return real_purge(candidate, **kwargs)

    monkeypatch.setattr(lifecycle, "purge", flaky_purge)
    assert lifecycle.purge_due() == 1
    assert User.objects.filter(pk=bad.pk).exists()
    assert not User.objects.filter(pk=good.pk).exists()
    failure = next(r for r in caplog.records if r.levelname == "ERROR")
    assert failure.name == "accounts" and failure.exc_info


def test_purge_without_due_check_deletes_a_not_due_user(user):
    """Admin "Delete now" purges regardless of the deletion window."""
    assert lifecycle.purge(user) is True
    assert not User.objects.filter(pk=user.pk).exists()


def test_purge_already_gone_user(user):
    stale = User.objects.get(pk=user.pk)
    lifecycle.purge(user)
    assert lifecycle.purge(stale) is False


def test_restore_after_concurrent_purge(api_client, user, monkeypatch):
    from accounts.views import account

    lifecycle.schedule_deletion(user)
    real_check = account.check_credentials

    def check_then_purge(*args, **kwargs):
        found = real_check(*args, **kwargs)
        lifecycle.purge(User.objects.get(pk=found.pk))  # The purge job wins the race.
        return found

    monkeypatch.setattr(account, "check_credentials", check_then_purge)
    resp = restore(api_client, user.email)
    assert resp.status_code == 401
    assert resp.json()["code"] == "invalid_credentials"
    assert not Session.objects.filter(user_id=user.pk).exists()


def test_restore_returns_false_when_not_pending(user):
    assert lifecycle.restore(user) is False
