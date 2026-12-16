from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.utils import timezone

from accounts.models import EmailCode, Session
from missions.models import RefusedUpload, SetAsideOperation
from subscriptions.models import StoreEvent

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)


def ago(days, hours=0):
    return timezone.now() - timedelta(days=days, hours=hours)


def session(user, **fields):
    return Session.objects.create(user=user, device_label="iPhone (iOS 18.2)", **fields)


def test_ended_sign_ins_go_30_days_after_ending(user):
    signed_out_long_ago = session(user, revoked_at=ago(31), revoke_reason="sign_out")
    signed_out_lately = session(user, revoked_at=ago(29), revoke_reason="sign_out")
    # Unused for 180 days ends a sign-in; it goes 30 days after that.
    idle_long = session(user, last_refreshed_at=ago(211))
    idle_just_expired = session(user, last_refreshed_at=ago(185))
    live = session(user, last_refreshed_at=ago(2))

    call_command("prune_records")

    left = set(Session.objects.values_list("id", flat=True))
    assert signed_out_long_ago.id not in left
    assert idle_long.id not in left
    assert {signed_out_lately.id, idle_just_expired.id, live.id} <= left


def test_email_codes_go_a_day_after_they_expire(user):
    def code(expires_at):
        return EmailCode.objects.create(
            user=user, purpose="confirm_email", code_hash="x", expires_at=expires_at
        )

    old = code(ago(1, hours=1))
    recent = code(ago(0, hours=23))
    current = code(timezone.now() + timedelta(minutes=10))

    call_command("prune_records")

    left = set(EmailCode.objects.values_list("id", flat=True))
    assert old.id not in left
    assert {recent.id, current.id} <= left


def test_refused_and_set_aside_uploads_go_after_90_days(user):
    refused_old = RefusedUpload.objects.create(user=user, body="{}", code="x", detail="x")
    refused_new = RefusedUpload.objects.create(user=user, body="{}", code="x", detail="x")
    RefusedUpload.objects.filter(pk=refused_old.pk).update(received_at=ago(91))
    RefusedUpload.objects.filter(pk=refused_new.pk).update(received_at=ago(89))
    aside_old = SetAsideOperation.objects.create(
        user=user, batch_id=uuid4(), operation={}, reason="x"
    )
    aside_new = SetAsideOperation.objects.create(
        user=user, batch_id=uuid4(), operation={}, reason="x"
    )
    SetAsideOperation.objects.filter(pk=aside_old.pk).update(received_at=ago(91))
    SetAsideOperation.objects.filter(pk=aside_new.pk).update(received_at=ago(89))

    call_command("prune_records")

    assert list(RefusedUpload.objects.values_list("id", flat=True)) == [refused_new.id]
    assert list(SetAsideOperation.objects.values_list("id", flat=True)) == [aside_new.id]


def test_store_events_go_after_two_years():
    StoreEvent.objects.create(id="old", type="RENEWAL", payload={})
    StoreEvent.objects.create(id="new", type="RENEWAL", payload={})
    StoreEvent.objects.filter(id="old").update(received_at=ago(731))
    StoreEvent.objects.filter(id="new").update(received_at=ago(729))

    call_command("prune_records")

    assert list(StoreEvent.objects.values_list("id", flat=True)) == ["new"]


def test_reports_what_it_pruned(user, capsys):
    session(user, revoked_at=ago(31), revoke_reason="sign_out")
    call_command("prune_records")
    out = capsys.readouterr().out
    assert "Pruned 1 ended sign-ins." in out
    assert "Pruned 0 email codes." in out
    assert "Pruned 0 refused uploads and 0 set-aside operations." in out
    assert "Pruned 0 store events." in out
