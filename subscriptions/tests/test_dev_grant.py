import importlib

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.utils import timezone

from subscriptions.access import active_subscription
from subscriptions.models import Subscription

pytestmark = pytest.mark.django_db
debug_on = override_settings(DEBUG=True)


@debug_on
def test_grant_with_no_end(user):
    call_command("dev_grant", user.email, "platoon")
    sub = active_subscription(user)
    assert (sub.plan, sub.source, sub.expires_at) == ("platoon", "dev", None)


@debug_on
def test_new_grant_replaces_the_last(user):
    call_command("dev_grant", user.email, "squad")
    call_command("dev_grant", user.email, "company", "--days", "30")
    assert active_subscription(user).plan == "company"
    assert Subscription.objects.filter(user=user, expires_at__isnull=True).count() == 0


@debug_on
def test_minutes(user):
    call_command("dev_grant", user.email, "squad", "--minutes", "2")
    sub = active_subscription(user)
    assert sub.expires_at <= timezone.now() + timezone.timedelta(minutes=2)


@debug_on
def test_op_pass(user):
    call_command("dev_grant", user.email, "squad", "--pass")
    assert Subscription.objects.get(user=user).kind == "op_pass"
    assert active_subscription(user) is None


@debug_on
def test_off(user):
    call_command("dev_grant", user.email, "squad")
    call_command("dev_grant", user.email, "--off")
    assert active_subscription(user) is None


@debug_on
def test_unknown_email():
    with pytest.raises(CommandError):
        call_command("dev_grant", "nobody@example.com", "squad")


@override_settings(DEBUG=False)
def test_refuses_outside_development(user):
    with pytest.raises(CommandError):
        call_command("dev_grant", user.email, "squad")


def test_team_rows_become_battalion(user):
    sub = Subscription.objects.create(user=user, starts_at=timezone.now())
    Subscription.objects.filter(pk=sub.pk).update(plan="team")
    migration = importlib.import_module("subscriptions.migrations.0003_team_to_battalion")
    migration.team_to_battalion(apps, None)
    sub.refresh_from_db()
    assert sub.plan == "battalion"
