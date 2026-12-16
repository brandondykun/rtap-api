import importlib
from datetime import timedelta

import pytest
from django.contrib.admin.models import CHANGE, DELETION, LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.test import Client
from django.urls import clear_url_caches, resolve, reverse
from django.utils import timezone

from accounts import lifecycle
from accounts.codes import issue_code
from accounts.models import EmailCode, RetiredPublicId, Session, User
from accounts.sessions import start_session
from accounts.tests.test_email_failures import use_failing_mail
from conftest import PASSWORD
from subscriptions.models import Subscription

ADMIN_EMAIL = "admin@example.com"


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    """Admin pages use {% static %}; the manifest storage needs collectstatic, tests don't."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def superuser(db):
    return User.objects.create_superuser(ADMIN_EMAIL, PASSWORD)


@pytest.fixture
def admin_client(superuser):
    client = Client()
    client.force_login(superuser)
    return client


def url(name, *args):
    return reverse(f"admin:accounts_user_{name}", args=args)


def change_url(user):
    return reverse("admin:accounts_user_change", args=[user.pk])


def run_detail_action(client, name, user):
    """Detail actions confirm in an unfold dialog: GET shows it, POST runs the action."""
    action_url = url(name, user.pk)
    assert client.get(action_url).status_code == 200
    return client.post(action_url, {"_form_submitted": "on"})


def run_bulk_action(client, name, *users):
    return client.post(
        reverse("admin:accounts_user_changelist"),
        {"action": name, "_selected_action": [str(u.pk) for u in users]},
    )


def logged(user, message_part, flag=CHANGE):
    return LogEntry.objects.filter(
        object_id=str(user.pk), action_flag=flag, change_message__icontains=message_part
    ).exists()


def live_sessions(user):
    return Session.objects.filter(user=user, revoked_at__isnull=True)


def changelist_emails(client, **params):
    resp = client.get(reverse("admin:accounts_user_changelist"), params)
    assert resp.status_code == 200
    return {u.email for u in resp.context["cl"].result_list}


# Dashboard


def test_dashboard_shows_user_totals(admin_client, user, unconfirmed_user):
    lifecycle.schedule_deletion(user)
    resp = admin_client.get(reverse("admin:index"))
    assert resp.status_code == 200
    stats = resp.context["stats"]
    assert stats["total"] == 3
    assert stats["confirmed"] == 2
    assert stats["unconfirmed"] == 1
    assert stats["pending_deletion"] == 1
    assert stats["signups_7d"] == 3
    assert stats["signups_30d"] == 3
    body = resp.content.decode()
    assert "Unconfirmed" in body
    assert "Scheduled for deletion" in body
    assert unconfirmed_user.email in body
    assert [u.email for u in resp.context["pending_deletions"]] == [user.email]


def test_dashboard_requires_staff(client, user):
    client.force_login(user)
    resp = client.get(reverse("admin:index"))
    assert resp.status_code == 302


# Changelist search and filters


def test_search_by_email_public_id_and_callsign(admin_client, user, unconfirmed_user):
    user.preferred_callsign = "VIPER 1"
    user.save()
    assert changelist_emails(admin_client, q="user@example") == {user.email}
    assert changelist_emails(admin_client, q=user.public_id) == {user.email}
    assert changelist_emails(admin_client, q="viper") == {user.email}


def test_confirmed_filter(admin_client, user, unconfirmed_user):
    assert changelist_emails(admin_client, email_confirmed="yes") == {user.email, ADMIN_EMAIL}
    assert changelist_emails(admin_client, email_confirmed="no") == {unconfirmed_user.email}


def test_pending_deletion_filter(admin_client, user, unconfirmed_user):
    lifecycle.schedule_deletion(user)
    assert changelist_emails(admin_client, pending_deletion="yes") == {user.email}
    assert user.email not in changelist_emails(admin_client, pending_deletion="no")


def test_changelist_shows_confirmed_badge(admin_client, user, unconfirmed_user):
    body = admin_client.get(reverse("admin:accounts_user_changelist")).content.decode()
    assert "Confirmed" in body
    assert "Unconfirmed" in body


# Change page


def test_change_page_has_tabs(admin_client, user):
    start_session(user, "iPhone")
    issue_code(user, "confirm_email")
    resp = admin_client.get(change_url(user))
    assert resp.status_code == 200
    body = resp.content.decode()
    for tab in ("Account", "Security", "Codes", "Deletion"):
        assert tab in body
    assert "iPhone" in body


# Actions


def test_confirm_email(admin_client, unconfirmed_user):
    resp = run_detail_action(admin_client, "confirm_email", unconfirmed_user)
    assert resp.status_code == 302
    unconfirmed_user.refresh_from_db()
    assert unconfirmed_user.email_confirmed
    assert logged(unconfirmed_user, "Confirmed email")


def test_confirm_email_bulk(admin_client, user, unconfirmed_user):
    confirmed_at = user.email_confirmed_at
    run_bulk_action(admin_client, "confirm_email_selected", user, unconfirmed_user)
    user.refresh_from_db()
    unconfirmed_user.refresh_from_db()
    assert unconfirmed_user.email_confirmed
    assert user.email_confirmed_at == confirmed_at
    assert logged(unconfirmed_user, "Confirmed email")


def test_resend_confirmation_skips_cooldown(admin_client, unconfirmed_user):
    issue_code(unconfirmed_user, "confirm_email")
    resp = run_detail_action(admin_client, "resend_confirmation", unconfirmed_user)
    assert resp.status_code == 302
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [unconfirmed_user.email]
    assert EmailCode.objects.filter(
        user=unconfirmed_user, purpose="confirm_email", used_at__isnull=True
    ).exists()
    assert logged(unconfirmed_user, "confirmation")


def test_send_password_reset(admin_client, user):
    resp = run_detail_action(admin_client, "send_password_reset", user)
    assert resp.status_code == 302
    assert len(mail.outbox) == 1
    assert "Reset" in mail.outbox[0].subject
    assert EmailCode.objects.filter(user=user, purpose="reset_password").exists()
    assert logged(user, "password reset")


@pytest.mark.parametrize("action", ["send_password_reset", "resend_confirmation"])
def test_email_action_reports_send_failure(admin_client, unconfirmed_user, settings, action):
    use_failing_mail(settings)
    resp = run_detail_action(admin_client, action, unconfirmed_user)
    assert resp.status_code == 302
    texts = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any(t.startswith("Could not send") for t in texts)
    assert not any(t.startswith("Sent") for t in texts)
    assert not logged(unconfirmed_user, "Sent")


def test_end_all_sessions(admin_client, user):
    start_session(user)
    start_session(user)
    resp = run_detail_action(admin_client, "end_sessions", user)
    assert resp.status_code == 302
    assert not live_sessions(user).exists()
    assert Session.objects.filter(user=user, revoke_reason="admin").count() == 2
    assert logged(user, "Ended all sessions")


def test_end_all_sessions_bulk(admin_client, user, unconfirmed_user):
    start_session(user)
    start_session(unconfirmed_user)
    run_bulk_action(admin_client, "end_sessions_selected", user, unconfirmed_user)
    assert not Session.objects.filter(revoked_at__isnull=True).exists()
    assert logged(user, "Ended all sessions")
    assert logged(unconfirmed_user, "Ended all sessions")


def test_deactivate_revokes_sessions(admin_client, user):
    start_session(user)
    resp = run_detail_action(admin_client, "deactivate", user)
    assert resp.status_code == 302
    user.refresh_from_db()
    assert not user.is_active
    assert not live_sessions(user).exists()
    assert Session.objects.filter(user=user, revoke_reason="deactivated").exists()
    assert logged(user, "Deactivated")


def test_deactivate_bulk_skips_self(admin_client, superuser, user):
    start_session(user)
    run_bulk_action(admin_client, "deactivate_selected", user, superuser)
    user.refresh_from_db()
    superuser.refresh_from_db()
    assert not user.is_active
    assert superuser.is_active
    assert logged(user, "Deactivated")


def test_reactivate(admin_client, user):
    lifecycle.deactivate(user)
    resp = run_detail_action(admin_client, "reactivate", user)
    assert resp.status_code == 302
    user.refresh_from_db()
    assert user.is_active
    assert logged(user, "Reactivated")


def test_reactivate_bulk(admin_client, user, unconfirmed_user):
    lifecycle.deactivate(user)
    lifecycle.deactivate(unconfirmed_user)
    run_bulk_action(admin_client, "reactivate_selected", user, unconfirmed_user)
    assert User.objects.filter(is_active=False).count() == 0
    assert logged(unconfirmed_user, "Reactivated")


def test_restore(admin_client, user):
    lifecycle.schedule_deletion(user)
    resp = run_detail_action(admin_client, "restore", user)
    assert resp.status_code == 302
    user.refresh_from_db()
    assert not user.pending_deletion
    assert user.deletion_due_at is None
    assert logged(user, "Restored")


def test_restore_bulk(admin_client, user):
    lifecycle.schedule_deletion(user)
    run_bulk_action(admin_client, "restore_selected", user)
    user.refresh_from_db()
    assert not user.pending_deletion
    assert logged(user, "Restored")


def test_schedule_deletion(admin_client, user):
    # For a deletion asked for by email: the same 30 days, email and sign-out as in the app.
    start_session(user)
    mail.outbox.clear()
    resp = run_detail_action(admin_client, "schedule_deletion", user)
    assert resp.status_code == 302
    user.refresh_from_db()
    assert user.pending_deletion
    assert user.deletion_due_at is not None
    assert not live_sessions(user).exists()
    assert [m.to for m in mail.outbox] == [[user.email]]
    assert logged(user, "Scheduled for deletion")


def test_schedule_deletion_hidden_when_pending_or_self(admin_client, superuser, user):
    assert url("schedule_deletion", user.pk) in admin_client.get(change_url(user)).content.decode()
    lifecycle.schedule_deletion(user)
    body = admin_client.get(change_url(user)).content.decode()
    assert url("schedule_deletion", user.pk) not in body
    body = admin_client.get(change_url(superuser)).content.decode()
    assert url("schedule_deletion", superuser.pk) not in body


def test_actions_hidden_when_not_applicable(admin_client, user):
    body = admin_client.get(change_url(user)).content.decode()
    assert url("deactivate", user.pk) in body
    assert url("reactivate", user.pk) not in body
    assert url("restore", user.pk) not in body
    assert url("confirm_email", user.pk) not in body
    resp = admin_client.post(url("reactivate", user.pk), {"_form_submitted": "on"})
    assert resp.status_code == 403


def test_htmx_dialog_submit_redirects_whole_page(admin_client, user):
    resp = admin_client.post(
        url("end_sessions", user.pk), {"_form_submitted": "on"}, headers={"HX-Request": "true"}
    )
    assert resp.status_code == 200
    assert resp["HX-Redirect"] == change_url(user)


def test_delete_now_confirms_then_purges(admin_client, user):
    public_id = user.public_id
    pk = user.pk
    resp = admin_client.get(url("delete_now", pk))
    assert resp.status_code == 200
    assert user.email in resp.content.decode()
    assert User.objects.filter(pk=pk).exists()

    resp = admin_client.post(url("delete_now", pk), {"confirm": "yes"})
    assert resp.status_code == 302
    assert resp["Location"] == reverse("admin:accounts_user_changelist")
    assert not User.objects.filter(pk=pk).exists()
    assert RetiredPublicId.objects.filter(public_id=public_id).exists()
    assert LogEntry.objects.filter(object_id=str(pk), action_flag=DELETION).exists()


def test_delete_now_refuses_own_account(admin_client, superuser):
    assert (
        url("delete_now", superuser.pk)
        not in admin_client.get(change_url(superuser)).content.decode()
    )
    resp = admin_client.post(url("delete_now", superuser.pk), {"confirm": "yes"})
    assert resp.status_code == 403
    assert User.objects.filter(pk=superuser.pk).exists()


def test_standard_delete_retires_public_id(admin_client, user):
    public_id = user.public_id
    resp = admin_client.post(reverse("admin:accounts_user_delete", args=[user.pk]), {"post": "yes"})
    assert resp.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()
    assert RetiredPublicId.objects.filter(public_id=public_id).exists()


def bulk_delete(client, *users):
    return client.post(
        reverse("admin:accounts_user_changelist"),
        {
            "action": "delete_selected",
            "post": "yes",
            "_selected_action": [str(u.pk) for u in users],
        },
        follow=True,
    )


def test_bulk_delete_of_users_with_email_codes(admin_client, user):
    """Email codes are read-only in the admin, but they go with their account.

    They don't block deleting it."""
    issue_code(user, EmailCode.Purpose.CONFIRM_EMAIL)
    resp = run_bulk_action(admin_client, "delete_selected", user)
    assert resp.status_code == 200
    assert not resp.context["perms_lacking"]
    resp = bulk_delete(admin_client, user)
    assert resp.status_code == 200
    assert not User.objects.filter(pk=user.pk).exists()
    assert not EmailCode.objects.filter(user_id=user.pk).exists()


def test_standard_delete_of_user_with_email_codes(admin_client, user):
    issue_code(user, EmailCode.Purpose.CONFIRM_EMAIL)
    page = admin_client.get(reverse("admin:accounts_user_delete", args=[user.pk]))
    assert not page.context["perms_lacking"]
    resp = admin_client.post(reverse("admin:accounts_user_delete", args=[user.pk]), {"post": "yes"})
    assert resp.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()


def test_email_codes_stay_read_only(admin_client, user):
    issue_code(user, EmailCode.Purpose.CONFIRM_EMAIL)
    code = EmailCode.objects.get(user=user)
    delete_url = reverse("admin:accounts_emailcode_delete", args=[code.pk])
    resp = admin_client.post(delete_url, {"post": "yes"})
    assert resp.status_code == 403
    assert EmailCode.objects.filter(pk=code.pk).exists()


def test_bulk_delete_skips_own_account(admin_client, superuser, user):
    resp = bulk_delete(admin_client, superuser, user)
    assert resp.status_code == 200
    assert User.objects.filter(pk=superuser.pk).exists()
    assert not User.objects.filter(pk=user.pk).exists()
    texts = [str(m) for m in resp.context["messages"]]
    assert any(t.startswith("Skipped your own account") for t in texts)


def test_bulk_delete_confirmation_leaves_out_own_account(admin_client, superuser, user):
    resp = run_bulk_action(admin_client, "delete_selected", superuser, user)
    assert resp.status_code == 200
    assert list(resp.context["queryset"]) == [user]


def test_bulk_delete_of_only_own_account_deletes_nothing(admin_client, superuser):
    resp = bulk_delete(admin_client, superuser)
    assert resp.status_code == 200
    assert User.objects.filter(pk=superuser.pk).exists()


def test_standard_delete_refuses_own_account(admin_client, superuser):
    resp = admin_client.post(
        reverse("admin:accounts_user_delete", args=[superuser.pk]), {"post": "yes"}
    )
    assert resp.status_code == 403
    assert User.objects.filter(pk=superuser.pk).exists()


# Change form and add form


def change_form_data(user, **overrides):
    data = {
        "email": user.email,
        "preferred_callsign": user.preferred_callsign,
        "is_active": "on" if user.is_active else "",
        "is_staff": "",
        "is_superuser": "",
        "date_joined_0": user.date_joined.strftime("%Y-%m-%d"),
        "date_joined_1": user.date_joined.strftime("%H:%M:%S"),
        "subscriptions-TOTAL_FORMS": "0",
        "subscriptions-INITIAL_FORMS": "0",
        "subscriptions-2-TOTAL_FORMS": "0",
        "subscriptions-2-INITIAL_FORMS": "0",
        "sessions-TOTAL_FORMS": "0",
        "sessions-INITIAL_FORMS": "0",
        "email_codes-TOTAL_FORMS": "0",
        "email_codes-INITIAL_FORMS": "0",
        "terms_acceptances-TOTAL_FORMS": "0",
        "terms_acceptances-INITIAL_FORMS": "0",
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v != ""}


def test_unchecking_is_active_revokes_sessions(admin_client, user):
    start_session(user)
    resp = admin_client.post(change_url(user), change_form_data(user, is_active=""))
    assert resp.status_code == 302, resp.context["adminform"].form.errors
    user.refresh_from_db()
    assert not user.is_active
    assert not live_sessions(user).exists()
    assert Session.objects.filter(user=user, revoke_reason="deactivated").exists()


def test_add_superuser_with_email(admin_client):
    resp = admin_client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": " New.Admin@Example.com ",
            "password1": "a long admin pass 77",
            "password2": "a long admin pass 77",
            "is_staff": "on",
            "is_superuser": "on",
        },
    )
    assert resp.status_code == 302, resp.context["adminform"].form.errors
    created = User.objects.get(email="new.admin@example.com")
    assert created.is_staff and created.is_superuser
    assert created.check_password("a long admin pass 77")
    assert created.password != "a long admin pass 77"


def test_add_rejects_existing_email_any_case(admin_client, user):
    resp = admin_client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": "USER@example.com",
            "password1": "a long pass 77x",
            "password2": "a long pass 77x",
        },
    )
    assert resp.status_code == 200
    assert "email" in resp.context["adminform"].form.errors


# Other models


def test_session_admin_ends_one_session(admin_client, user):
    keep = start_session(user).session
    end = start_session(user).session
    resp = admin_client.post(
        reverse("admin:accounts_session_changelist"),
        {"action": "end_selected_sessions", "_selected_action": [str(end.pk)]},
    )
    assert resp.status_code == 302
    end.refresh_from_db()
    keep.refresh_from_db()
    assert end.revoke_reason == "admin"
    assert keep.revoked_at is None
    assert LogEntry.objects.filter(object_id=str(end.pk), action_flag=CHANGE).exists()


def test_session_admin_live_filter(admin_client, user):
    live = start_session(user).session
    ended = start_session(user).session
    lifecycle.sessions.revoke(ended, "admin")
    resp = admin_client.get(reverse("admin:accounts_session_changelist"), {"live": "yes"})
    assert [s.pk for s in resp.context["cl"].result_list] == [live.pk]
    resp = admin_client.get(reverse("admin:accounts_session_changelist"), {"live": "no"})
    assert [s.pk for s in resp.context["cl"].result_list] == [ended.pk]


def test_session_live_filter_counts_idle_sessions_as_ended(admin_client, user):
    idle = start_session(user).session
    Session.objects.filter(pk=idle.pk).update(
        last_refreshed_at=timezone.now() - timedelta(days=181)
    )
    resp = admin_client.get(reverse("admin:accounts_session_changelist"), {"live": "yes"})
    assert list(resp.context["cl"].result_list) == []


def test_email_code_admin_is_read_only_and_hides_hash(admin_client, user, superuser):
    issue_code(user, "confirm_email")
    code = EmailCode.objects.get(user=user)
    resp = admin_client.get(reverse("admin:accounts_emailcode_changelist"))
    assert resp.status_code == 200
    assert code.code_hash not in resp.content.decode()
    resp = admin_client.get(reverse("admin:accounts_emailcode_change", args=[code.pk]))
    assert resp.status_code == 200
    assert code.code_hash not in resp.content.decode()
    assert admin_client.get(reverse("admin:accounts_emailcode_add")).status_code == 403
    resp = admin_client.post(
        reverse("admin:accounts_emailcode_change", args=[code.pk]), {"attempts": "0"}
    )
    assert resp.status_code == 403


def test_retired_public_id_admin_is_read_only(admin_client):
    RetiredPublicId.objects.create(public_id="ABCD-EFGH")
    assert admin_client.get(reverse("admin:accounts_retiredpublicid_changelist")).status_code == 200
    assert admin_client.get(reverse("admin:accounts_retiredpublicid_add")).status_code == 403


def test_log_entry_admin_is_read_only(admin_client, user):
    run_detail_action(admin_client, "end_sessions", user)
    entry = LogEntry.objects.latest("action_time")
    assert admin_client.get(reverse("admin:admin_logentry_changelist")).status_code == 200
    resp = admin_client.get(reverse("admin:admin_logentry_change", args=[entry.pk]))
    assert resp.status_code == 200
    assert admin_client.get(reverse("admin:admin_logentry_add")).status_code == 403
    resp = admin_client.post(
        reverse("admin:admin_logentry_delete", args=[entry.pk]), {"post": "yes"}
    )
    assert resp.status_code == 403
    assert LogEntry.objects.filter(pk=entry.pk).exists()


def test_other_admin_pages_load(admin_client, user):
    start_session(user)
    for name in (
        "admin:accounts_session_changelist",
        "admin:auth_group_changelist",
        "admin:auth_group_add",
    ):
        assert admin_client.get(reverse(name)).status_code == 200
    session = Session.objects.get(user=user)
    resp = admin_client.get(reverse("admin:accounts_session_change", args=[session.pk]))
    assert resp.status_code == 200
    resp = admin_client.get(reverse("admin:auth_user_password_change", args=[user.pk]))
    assert resp.status_code == 200


# Admin path


@pytest.fixture
def reload_urls(settings):
    import config.urls

    def apply(admin_path):
        settings.DJANGO_ADMIN_PATH = admin_path
        importlib.reload(config.urls)
        clear_url_caches()

    original = settings.DJANGO_ADMIN_PATH
    yield apply
    settings.DJANGO_ADMIN_PATH = original
    importlib.reload(config.urls)
    clear_url_caches()


def test_admin_path_follows_setting(reload_urls):
    reload_urls("backstage/")
    assert resolve("/backstage/").url_name == "index"
    assert reverse("admin:index") == "/backstage/"


def test_admin_path_default():
    assert reverse("admin:index") == "/admin/"


def test_admin_sets_password_and_ends_sessions(admin_client, user):
    start_session(user)
    start_session(user)
    resp = admin_client.post(
        reverse("admin:auth_user_password_change", args=[user.pk]),
        {"password1": "brand new pass 512", "password2": "brand new pass 512"},
    )
    assert resp.status_code == 302
    user.refresh_from_db()
    assert user.check_password("brand new pass 512")
    assert not live_sessions(user).exists()
    assert Session.objects.filter(user=user, revoke_reason="admin").count() == 2
    assert logged(user, "password change")


def test_admin_password_form_error_keeps_sessions(admin_client, user):
    start_session(user)
    resp = admin_client.post(
        reverse("admin:auth_user_password_change", args=[user.pk]),
        {"password1": "brand new pass 512", "password2": "different pass 512"},
    )
    assert resp.status_code == 200
    assert live_sessions(user).count() == 1


def run_session_action(client, session, **headers):
    action_url = reverse("admin:accounts_session_end_session", args=[session.pk])
    assert client.get(action_url).status_code == 200
    return client.post(action_url, {"_form_submitted": "on"}, headers=headers)


def test_session_admin_end_session_detail_action(admin_client, user):
    keep = start_session(user).session
    end = start_session(user).session
    detail = reverse("admin:accounts_session_change", args=[end.pk])
    assert reverse("admin:accounts_session_end_session", args=[end.pk]) in (
        admin_client.get(detail).content.decode()
    )
    resp = run_session_action(admin_client, end)
    assert resp.status_code == 302
    assert resp["Location"] == detail
    end.refresh_from_db()
    keep.refresh_from_db()
    assert end.revoke_reason == "admin"
    assert keep.revoked_at is None
    assert LogEntry.objects.filter(object_id=str(end.pk), change_message="Ended session").exists()


def test_session_admin_end_session_row_action_via_htmx(admin_client, user):
    session = start_session(user).session
    changelist = admin_client.get(reverse("admin:accounts_session_changelist")).content.decode()
    assert reverse("admin:accounts_session_end_session", args=[session.pk]) in changelist
    resp = run_session_action(admin_client, session, **{"HX-Request": "true"})
    assert resp.status_code == 200
    assert resp["HX-Redirect"] == reverse("admin:accounts_session_change", args=[session.pk])
    session.refresh_from_db()
    assert session.revoke_reason == "admin"


def test_session_admin_end_session_already_ended(admin_client, user):
    session = start_session(user).session
    lifecycle.sessions.revoke(session, "sign_out")
    resp = run_session_action(admin_client, session)
    assert resp.status_code == 302
    session.refresh_from_db()
    assert session.revoke_reason == "sign_out"
    assert not LogEntry.objects.filter(object_id=str(session.pk)).exists()


def _inlines(resp):
    return {i.opts.verbose_name_plural: i for i in resp.context["inline_admin_formsets"]}


def test_free_access_and_store_purchases_are_separate_tabs(admin_client, user):
    now = timezone.now()
    grant = Subscription.objects.create(user=user, source="admin", starts_at=now)
    bought = Subscription.objects.create(user=user, source="app_store", starts_at=now)
    resp = admin_client.get(change_url(user))
    inlines = _inlines(resp)
    free, store = inlines["Free access"], inlines["Store purchases"]
    assert [f.instance for f in free.formset.forms] == [grant]
    assert [f.instance for f in store.formset.forms] == [bought]
    # A purchase is read-only: RevenueCat's next report would undo a change made here.
    assert not store.has_change_permission and not store.has_add_permission
    assert free.has_change_permission
    # Both list closed cards; new free access comes from the grant form, not a blank card.
    assert free.opts.collapsible and store.opts.collapsible
    assert not free.has_add_permission
    # A grant made here is free access or a dev test grant, never a fake store purchase.
    source_choices = [c[0] for c in free.formset.empty_form.fields["source"].choices]
    assert source_choices == ["admin", "dev"]


def test_free_access_tab_says_how_and_links_the_grant_form_for_this_user(admin_client, user):
    body = admin_client.get(change_url(user)).content.decode()
    assert "To give this user free access" in body
    assert "No free access yet." in body
    grant_url = reverse("admin:subscriptions_subscription_add") + f"?user={user.pk}"
    assert f'href="{grant_url}"' in body
    form = admin_client.get(grant_url).context["adminform"].form
    assert str(form.initial["user"]) == str(user.pk)
