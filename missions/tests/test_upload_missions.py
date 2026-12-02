import json
import time
import uuid

import pytest

from missions.lifecycle import delete_mission, remove_member
from missions.models import (
    MapItem,
    MapItemOverlay,
    Mission,
    MissionEvent,
    MissionMember,
    Overlay,
    RefusedUpload,
    SetAsideOperation,
)

from .conftest import client_for, make_mission, make_user, upload

pytestmark = pytest.mark.django_db

YEAR_MS = 365 * 24 * 60 * 60 * 1000


def now_ms():
    return int(time.time() * 1000)


def put(mission_id, name="Op", t=None, **extra):
    t = now_ms() if t is None else t
    data = {"name": name, "created_at": t, "updated_at": t, **extra}
    return {"op": "PUT", "type": "missions", "id": str(mission_id), "data": data}


def patch(mission_id, **data):
    return {"op": "PATCH", "type": "missions", "id": str(mission_id), "data": data}


def delete(table, row_id):
    return {"op": "DELETE", "type": table, "id": str(row_id)}


def add_children(mission, by):
    item = MapItem.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        kind="point",
        geometry="{}",
        created_by=by.public_id,
        updated_by=by.public_id,
        created_at=1,
        updated_at=1,
    )
    overlay = Overlay.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        name="Phase 1",
        sort_order=0,
        created_by=by.public_id,
        created_at=1,
        updated_at=1,
    )
    link = MapItemOverlay.objects.create(
        id=uuid.uuid4(), mission=mission, map_item=item, overlay=overlay, created_at=1
    )
    return item, overlay, link


def device_delete_ops(mission, item, overlay, link):
    return [
        delete("map_item_overlays", link.id),
        delete("overlays", overlay.id),
        delete("map_items", item.id),
        delete("missions", mission.id),
    ]


def test_put_creates_mission_and_owner():
    user = make_user("u@x.com")
    mission_id = uuid.uuid4()
    res = upload(client_for(user), [put(mission_id, "Bridge", t=1000, created_by="device-x")])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    mission = Mission.objects.get(pk=mission_id)
    assert mission.name == "Bridge"
    assert mission.owner == user
    assert mission.created_by == user.public_id
    assert mission.created_at == 1000
    assert mission.updated_at == 1000
    assert mission.deleted_at is None
    member = MissionMember.objects.get(mission=mission)
    assert member.user == user
    assert member.state == MissionMember.State.ACTIVE


def test_retry_is_idempotent():
    user = make_user("u@x.com")
    client = client_for(user)
    ops = [put(uuid.uuid4(), "A", t=1000), put(uuid.uuid4(), "B", t=1000)]
    assert upload(client, ops).status_code == 200
    res = upload(client, ops)
    assert res.status_code == 200
    assert res.json() == {"set_aside": []}
    assert Mission.objects.count() == 2
    assert MissionMember.objects.count() == 2

    gone = uuid.uuid4()
    assert upload(client, [delete("missions", gone)]).status_code == 200
    assert upload(client, [delete("missions", gone)]).status_code == 200


def test_owner_renames():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    t = now_ms()
    res = upload(client, [patch(mission.id, name="Renamed", updated_at=t)])
    assert res.status_code == 200
    mission.refresh_from_db()
    assert mission.name == "Renamed"
    assert mission.updated_at == t

    res = upload(client, [put(mission.id, "Replaced", t=t + 1, created_by="device-x")])
    assert res.status_code == 200
    created_at = mission.created_at
    mission.refresh_from_db()
    assert mission.name == "Replaced"
    assert mission.created_at == created_at  # a replacing PUT keeps the original
    assert mission.created_by == owner.public_id


def test_member_rules():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(member)

    res = upload(client, [patch(mission.id, name="Mine", updated_at=now_ms())])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    assert res.json()["data"] == {"index": 0}

    t = now_ms() + 5
    res = upload(client, [patch(mission.id, updated_at=t)])
    assert res.status_code == 200
    mission.refresh_from_db()
    assert mission.updated_at >= t - 5
    assert mission.name == "Op"

    res = upload(client, [put(mission.id, "Mine")])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"

    res = upload(client, [delete("missions", mission.id)])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    mission.refresh_from_db()
    assert mission.deleted_at is None
    assert RefusedUpload.objects.count() == 3


def test_put_of_someone_elses_or_deleted_mission():
    owner, stranger = make_user("o@x.com"), make_user("s@x.com")
    mission = make_mission(owner)
    res = upload(client_for(stranger), [put(mission.id, "Mine")])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    mission.refresh_from_db()
    assert mission.owner == owner
    assert mission.name == "Op"

    member = make_user("m@x.com")
    deleted = make_mission(owner, members=[member])
    delete_mission(deleted)
    deleted.refresh_from_db()
    assert deleted.deleted_at is not None
    res = upload(client_for(stranger), [put(deleted.id, "Back")])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    # The owner's own (other device's) edit is set aside, not refused.
    res = upload(client_for(owner), [put(deleted.id, "Back")])
    assert res.status_code == 200
    assert res.json() == {"set_aside": [{"index": 0, "reason": "mission_deleted"}]}
    deleted.refresh_from_db()
    assert deleted.name == "Op"


def test_patch_missing_mission_set_aside():
    user = make_user("u@x.com")
    mission_id = uuid.uuid4()
    op = patch(mission_id, name="Late", updated_at=now_ms())
    res = upload(client_for(user), [op, put(uuid.uuid4(), "Other")])
    assert res.status_code == 200
    assert res.json() == {"set_aside": [{"index": 0, "reason": "row_deleted"}]}
    stored = SetAsideOperation.objects.get()
    assert stored.user == user
    assert stored.operation == op
    assert stored.mission_id == mission_id
    assert stored.reason == "row_deleted"
    assert not Mission.objects.filter(pk=mission_id).exists()
    assert Mission.objects.count() == 1  # the rest of the batch applied


def test_set_aside_rolls_back_with_refused_batch():
    user, owner = make_user("u@x.com"), make_user("o@x.com")
    other = make_mission(owner)
    ops = [patch(uuid.uuid4(), name="Late"), patch(other.id, name="Mine")]
    res = upload(client_for(user), ops)
    assert res.status_code == 422
    assert not SetAsideOperation.objects.exists()
    assert json.loads(RefusedUpload.objects.get().body) == {"operations": ops}


def test_departing_member_upload():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, overlay, link = add_children(mission, member)
    row = MissionMember.objects.get(mission=mission, user=member)
    remove_member(mission, row, force=False)
    client = client_for(member)
    for op in (
        patch(mission.id, updated_at=now_ms()),
        put(mission.id, "Mine"),
        delete("missions", mission.id),
        delete("map_items", item.id),
    ):
        res = upload(client, [op])
        assert res.status_code == 422
        assert res.json()["code"] == "mission_departing"
        data = res.json()["data"]
        assert (data["index"], data["reason"], data["keep_copy"]) == (0, "removed", True)
        assert uuid.UUID(data["token"])
    assert RefusedUpload.objects.filter(code="mission_departing").count() == 4
    assert MapItem.objects.filter(pk=item.pk).exists()

    # Departing wins over "mission deleted": the device must copy the mission first.
    other = make_mission(owner, members=[member])
    delete_mission(other)
    res = upload(client, [patch(other.id, updated_at=now_ms())])
    assert res.json()["code"] == "mission_departing"


def test_owner_delete_as_device_sends_it():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, overlay, link = add_children(mission, owner)
    ops = device_delete_ops(mission, item, overlay, link)
    client = client_for(owner)
    res = upload(client, ops)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    assert MapItem.objects.filter(pk=item.pk).exists()
    assert Overlay.objects.filter(pk=overlay.pk).exists()
    assert MapItemOverlay.objects.filter(pk=link.pk).exists()
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    row = MissionMember.objects.get(mission=mission, user=member)
    assert row.state == MissionMember.State.DEPARTING
    assert row.departure_reason == MissionMember.Reason.MISSION_DELETED

    # The device retries after a lost response: still a success, still nothing deleted.
    res = upload(client, ops)
    assert res.status_code == 200, res.json()
    assert MapItem.objects.filter(pk=item.pk).exists()
    assert Mission.objects.filter(pk=mission.pk).exists()


def test_owner_delete_with_only_departing_members_keeps_children():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, overlay, link = add_children(mission, owner)
    remove_member(mission, MissionMember.objects.get(mission=mission, user=member), force=False)
    res = upload(client_for(owner), device_delete_ops(mission, item, overlay, link))
    assert res.status_code == 200
    assert MapItem.objects.filter(pk=item.pk).exists()
    mission.refresh_from_db()
    assert mission.deleted_at is not None


def test_owner_delete_alone():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item, overlay, link = add_children(mission, owner)
    res = upload(client_for(owner), device_delete_ops(mission, item, overlay, link))
    assert res.status_code == 200, res.json()
    assert not Mission.objects.filter(pk=mission.pk).exists()
    assert not MapItem.objects.exists()
    assert not Overlay.objects.exists()
    assert not MapItemOverlay.objects.exists()
    assert not MissionMember.objects.exists()


def test_member_child_delete_applies():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, overlay, link = add_children(mission, owner)
    res = upload(client_for(member), [delete("map_item_overlays", link.id)])
    assert res.status_code == 200
    assert not MapItemOverlay.objects.exists()
    res = upload(client_for(make_user("s@x.com")), [delete("map_items", item.id)])
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    assert MapItem.objects.filter(pk=item.pk).exists()


def test_older_rename_loses():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    assert upload(client, [patch(mission.id, name="Newer", updated_at=200)]).status_code == 200
    res = upload(client, [patch(mission.id, name="Older", updated_at=100)])
    assert res.status_code == 200
    assert res.json() == {"set_aside": []}
    mission.refresh_from_db()
    assert mission.name == "Newer"
    assert mission.field_times["name"] == 200
    assert mission.updated_at == 200


def test_future_clock_clamped():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    future = now_ms() + YEAR_MS
    res = upload(client_for(owner), [patch(mission.id, name="Future", updated_at=future)])
    assert res.status_code == 200
    after = now_ms()
    mission.refresh_from_db()
    assert mission.name == "Future"
    assert mission.field_times["name"] <= after
    assert mission.updated_at <= after

    # A normal edit a moment later still wins over the clamped one.
    res = upload(client_for(owner), [patch(mission.id, name="Now", updated_at=now_ms() + 1)])
    assert res.status_code == 200
    mission.refresh_from_db()
    assert mission.name == "Now"


def test_patch_without_updated_at_uses_server_clock():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    before = now_ms()
    assert upload(client_for(owner), [patch(mission.id, name="X")]).status_code == 200
    mission.refresh_from_db()
    assert mission.name == "X"
    assert before <= mission.field_times["name"] <= now_ms()


def test_edit_time():
    from missions.field_times import edit_time

    assert edit_time({"updated_at": 5, "created_at": 3}, 10) == 5
    assert edit_time({"created_at": 3}, 10) == 3
    assert edit_time({}, 10) == 10
    assert edit_time({"updated_at": 50}, 10) == 10


def test_apply_fields_only_records_written_columns():
    from missions.field_times import apply_fields

    mission = Mission(name="A", field_times={"name": 300}, updated_at=300)
    assert apply_fields(mission, {"name": "B", "updated_at": 200}, 200) == ["updated_at"]
    assert mission.name == "A"
    assert mission.field_times == {"name": 300, "updated_at": 200}
    assert mission.updated_at == 300
    assert apply_fields(mission, {"name": "C"}, 300) == ["name"]  # ties go to the newer upload
    assert mission.name == "C"


def test_member_patch_ignores_unknown_keys():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(member)
    res = upload(client, [patch(mission.id, updated_at=now_ms(), future_col="x")])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}

    for owner_only in ({"name": "Mine"}, {"created_at": 1}):
        res = upload(client, [patch(mission.id, updated_at=now_ms(), **owner_only)])
        assert res.status_code == 422
        assert res.json()["code"] == "forbidden_operation"
    mission.refresh_from_db()
    assert mission.name == "Op"


def test_owner_retry_of_rename_and_delete_is_set_aside():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(owner)
    t = now_ms()
    ops = [patch(mission.id, name="Final", updated_at=t), delete("missions", mission.id)]
    res = upload(client, ops)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    mission.refresh_from_db()
    assert (mission.name, mission.deleted_at is not None) == ("Final", True)
    deleted_at, events_before = mission.deleted_at, MissionEvent.objects.count()

    res = upload(client, ops)  # the response was lost; the device retries
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 0, "reason": "mission_deleted"}]}
    mission.refresh_from_db()
    assert (mission.name, mission.deleted_at) == ("Final", deleted_at)
    assert MissionEvent.objects.count() == events_before
    assert SetAsideOperation.objects.get().operation == ops[0]
    assert not RefusedUpload.objects.exists()


def test_owners_other_device_edit_of_deleted_mission_is_set_aside():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, overlay, link = add_children(mission, owner)
    delete_mission(mission)
    events_before = MissionEvent.objects.count()
    t = now_ms()
    ops = [
        patch(mission.id, name="Late", updated_at=t),
        put(mission.id, "Late", t=t),
        {"op": "PATCH", "type": "map_items", "id": str(item.id), "data": {"name": "x"}},
        {
            "op": "PUT",
            "type": "overlays",
            "id": str(overlay.id),
            "data": {
                "mission_id": str(mission.id),
                "name": "Late",
                "sort_order": 1,
                "created_at": 1,
                "updated_at": t,
            },
        },
    ]
    res = upload(client_for(owner), ops)
    assert res.status_code == 200, res.json()
    assert res.json() == {
        "set_aside": [{"index": i, "reason": "mission_deleted"} for i in range(4)]
    }
    stored = SetAsideOperation.objects.order_by("received_at")
    assert sorted(s.operation["op"] + s.operation["type"] for s in stored) == sorted(
        o["op"] + o["type"] for o in ops
    )
    assert all(s.mission_id == mission.id for s in stored)
    mission.refresh_from_db()
    item.refresh_from_db()
    overlay.refresh_from_db()
    assert (mission.name, item.name, overlay.name) == ("Op", None, "Phase 1")
    assert MissionEvent.objects.count() == events_before

    # Anyone else still gets forbidden.
    res = upload(client_for(make_user("s@x.com")), [ops[0]])
    assert res.json()["code"] == "forbidden_operation"


def test_put_of_fully_deleted_mission_is_set_aside():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    assert upload(client, [delete("missions", mission.id)]).status_code == 200
    assert not Mission.objects.filter(pk=mission.id).exists()

    res = upload(client, [put(mission.id, "Back")])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 0, "reason": "row_deleted"}]}
    assert not Mission.objects.exists()
    stored = SetAsideOperation.objects.get()
    assert (stored.reason, stored.mission_id) == ("row_deleted", mission.id)


def test_concurrent_mission_create_applies_as_edit(monkeypatch):
    from missions import upload as upload_module

    owner = make_user("o@x.com")
    mission = make_mission(owner, name="Old")
    real = upload_module.lock_mission
    calls = []

    def lock(mission_id):
        calls.append(mission_id)
        if len(calls) == 1:
            return None  # another upload inserts the mission after this read
        return real(mission_id)

    monkeypatch.setattr(upload_module, "lock_mission", lock)
    res = upload(client_for(owner), [put(mission.id, "New", t=mission.updated_at + 1)])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    mission.refresh_from_db()
    assert mission.name == "New"
    assert Mission.objects.count() == 1
    assert MissionMember.objects.filter(mission=mission).count() == 1


def test_upload_creates_sync_only():
    user = make_user("so@x.com")
    mission_id = uuid.uuid4()
    res = upload(client_for(user), [put(mission_id, "Bridge", t=1000)])
    assert res.status_code == 200, res.json()
    mission = Mission.objects.get(pk=mission_id)
    assert mission.sync_only is True
    assert mission.uncovered_since is None
