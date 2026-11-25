import uuid
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from accounts.models import User
from missions.models import DeletedRow, MapItem, Mission, MissionEvent, RefusedUpload
from subscriptions.models import Subscription

from .conftest import client_for, make_mission, make_user, upload
from .test_upload_map_data import item_data, op
from .test_upload_missions import delete, put

pytestmark = pytest.mark.django_db

dev = override_settings(DEBUG=True)


def seed():
    """Two accounts, a mission with an item and its log, a deleted mission, a refused upload."""
    owner = make_user("owner@example.com")
    other = make_user("other@example.com")
    mission = make_mission(owner, members=[other])
    item = op("PUT", "map_items", uuid.uuid4(), item_data(mission))
    assert upload(client_for(owner), [item]).status_code == 200
    gone = make_mission(owner, name="Gone")
    DeletedRow.objects.create(id=gone.id, table="missions", mission_id=gone.id)
    gone.delete()
    RefusedUpload.objects.create(user=owner, code="test", body="{}", detail="test")
    return owner, other


@dev
def test_clears_every_mission_table_and_keeps_accounts_and_subscriptions():
    owner, other = seed()
    assert MapItem.objects.exists() and MissionEvent.objects.exists()
    call_command("reset_dev_data", yes=True, stdout=StringIO())
    assert not Mission.objects.exists()
    assert not MapItem.objects.exists()
    assert not MissionEvent.objects.exists()
    assert not DeletedRow.objects.exists()
    assert not RefusedUpload.objects.exists()
    emails = set(User.objects.values_list("email", flat=True))
    assert emails == {"owner@example.com", "other@example.com"}
    assert Subscription.objects.filter(user=owner).exists()


@dev
def test_a_deleted_mission_id_can_be_uploaded_again_after_the_reset():
    """The fixtures reuse their ids: a deleted mission's id is refused until the reset."""
    owner = make_user("owner@example.com")
    client = client_for(owner)
    mission_id = uuid.uuid4()
    assert upload(client, [put(mission_id, "Mission 2")]).status_code == 200
    assert upload(client, [delete("missions", mission_id)]).status_code == 200
    blocked = upload(client, [put(mission_id, "Mission 2")])
    assert not (blocked.status_code == 200 and not blocked.json().get("set_aside"))
    call_command("reset_dev_data", yes=True, stdout=StringIO())
    res = upload(client, [put(mission_id, "Mission 2")])
    assert res.status_code == 200, res.json()
    assert not res.json().get("set_aside")
    assert Mission.objects.filter(pk=mission_id, deleted_at__isnull=True).exists()


@dev
def test_accounts_also_removes_every_account_that_is_not_staff():
    seed()
    admin = User.objects.create_superuser("admin@example.com", "pw-admin-123")
    call_command("reset_dev_data", yes=True, accounts=True, stdout=StringIO())
    assert list(User.objects.values_list("pk", flat=True)) == [admin.pk]
    assert not Subscription.objects.exists()
    assert not Mission.objects.exists()


@override_settings(DEBUG=False)
def test_refuses_outside_local_development():
    seed()
    with pytest.raises(CommandError, match="local development"):
        call_command("reset_dev_data", yes=True, stdout=StringIO())
    assert Mission.objects.exists()


@dev
def test_asks_first_and_stops_on_anything_but_yes():
    seed()
    out = StringIO()
    with mock.patch("builtins.input", return_value="n"):
        call_command("reset_dev_data", stdout=out)
    assert Mission.objects.exists()
    assert "Nothing deleted" in out.getvalue()
    with mock.patch("builtins.input", return_value="yes"):
        call_command("reset_dev_data", stdout=StringIO())
    assert not Mission.objects.exists()
