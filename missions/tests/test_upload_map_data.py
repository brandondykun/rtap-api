import json
import time
import uuid

import pytest

from missions.lifecycle import delete_mission, remove_member
from missions.models import (
    MapItem,
    MapItemOverlay,
    MissionMember,
    Overlay,
    RefusedUpload,
    SetAsideOperation,
)

from .conftest import client_for, make_mission, make_user, upload

pytestmark = pytest.mark.django_db

GEOMETRY = '{ "type" :"Point",\n  "coordinates": [ 1.50, -2.0e0 ] }'


def now_ms():
    return int(time.time() * 1000)


def item_data(mission, t=None, **extra):
    t = now_ms() if t is None else t
    data = {
        "mission_id": str(mission.id),
        "kind": "point",
        "geometry": GEOMETRY,
        "sidc": "10031000001211000000",
        "name": "Bridge",
        "notes": None,
        "style": None,
        "elevation_m": 12.5,
        "threat_range_m": None,
        "horizontal_range_m": None,
        "vertical_range_ft": None,
        "created_by": "device-x",
        "updated_by": "device-x",
        "created_at": t,
        "updated_at": t,
    }
    return {**data, **extra}


def overlay_data(mission, name="Phase 1", t=None, **extra):
    t = now_ms() if t is None else t
    data = {
        "mission_id": str(mission.id),
        "name": name,
        "sort_order": 0,
        "created_by": "device-x",
        "created_at": t,
        "updated_at": t,
    }
    return {**data, **extra}


def link_data(mission, item_id, overlay_id, t=None):
    return {
        "mission_id": str(mission.id),
        "map_item_id": str(item_id),
        "overlay_id": str(overlay_id),
        "created_at": now_ms() if t is None else t,
    }


def op(kind, table, row_id, data=None):
    operation = {"op": kind, "type": table, "id": str(row_id)}
    if data is not None:
        operation["data"] = data
    return operation


def refused(res, code, index=0, **extra):
    assert res.status_code == 422, res.json()
    assert res.json()["code"] == code
    data = dict(res.json()["data"])
    if code == "mission_departing":
        assert uuid.UUID(data.pop("token"))
        assert isinstance(data.pop("keep_copy"), bool)
    assert data == {"index": index, **extra}


def test_member_creates_edits_deletes_item():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item_id = uuid.uuid4()

    res = upload(client_for(member), [op("PUT", "map_items", item_id, item_data(mission, t=1000))])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    item = MapItem.objects.get(pk=item_id)
    assert item.mission == mission
    assert item.geometry == GEOMETRY  # byte for byte
    assert item.sidc == "10031000001211000000"
    assert item.elevation_m == 12.5
    assert item.created_by == member.public_id
    assert item.updated_by == member.public_id
    assert item.created_at == 1000
    assert item.updated_at == 1000

    t = now_ms()
    patch = {"name": "Ford", "notes": "shallow", "updated_by": "device-y", "updated_at": t}
    res = upload(client_for(owner), [op("PATCH", "map_items", item_id, patch)])
    assert res.status_code == 200, res.json()
    item.refresh_from_db()
    assert (item.name, item.notes) == ("Ford", "shallow")
    assert item.created_by == member.public_id
    assert item.updated_by == owner.public_id
    assert item.updated_at == t

    # A PUT that replaces the row keeps created_by and created_at.
    replace = item_data(mission, t=t + 1, name="Bridge 2", created_at=5)
    res = upload(client_for(owner), [op("PUT", "map_items", item_id, replace)])
    assert res.status_code == 200, res.json()
    item.refresh_from_db()
    assert item.name == "Bridge 2"
    assert item.created_by == member.public_id
    assert item.created_at == 1000
    assert item.updated_by == owner.public_id

    res = upload(client_for(owner), [op("DELETE", "map_items", item_id)])
    assert res.status_code == 200
    assert not MapItem.objects.filter(pk=item_id).exists()


def test_unknown_kind_and_sidc_accepted():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id = uuid.uuid4()
    data = item_data(mission, kind="hologram", sidc="NOT-A-SIDC", style='{"color":"#fff"}')
    res = upload(client_for(owner), [op("PUT", "map_items", item_id, data)])
    assert res.status_code == 200, res.json()
    item = MapItem.objects.get(pk=item_id)
    assert (item.kind, item.sidc, item.style) == ("hologram", "NOT-A-SIDC", '{"color":"#fff"}')


@pytest.mark.parametrize(
    "bad",
    [
        {"geometry": "{not json"},
        {"geometry": "NaN"},
        {"geometry": 5},
        {"style": "{not json"},
        {"elevation_m": "high"},
        {"elevation_m": "Infinity"},
        {"notes": "x" * 20_001},
        {"name": "x" * 257},
        {"kind": "x" * 33},
        {"mission_id": "not-a-uuid"},
        {"created_at": -1},
    ],
)
def test_invalid_item_data(bad):
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    good = op("PUT", "map_items", uuid.uuid4(), item_data(mission))
    res = upload(
        client_for(owner), [good, op("PUT", "map_items", uuid.uuid4(), item_data(mission, **bad))]
    )
    refused(res, "invalid_operation", index=1)
    assert RefusedUpload.objects.count() == 1
    assert not MapItem.objects.exists()


@pytest.mark.parametrize("missing", ["mission_id", "kind", "geometry", "created_at", "updated_at"])
def test_put_needs_required_item_columns(missing):
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    data = item_data(mission)
    del data[missing]
    res = upload(client_for(owner), [op("PUT", "map_items", uuid.uuid4(), data)])
    refused(res, "invalid_operation")


def test_infinite_number_literal_is_refused():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    body = json.dumps({"operations": [op("PUT", "map_items", uuid.uuid4(), item_data(mission))]})
    body = body.replace('"elevation_m": 12.5', '"elevation_m": 1e999')
    client = client_for(owner)
    res = client.post("/api/v1/sync/upload/", body, content_type="application/json")
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.get().body == body


def test_non_member_forbidden():
    owner, stranger = make_user("o@x.com"), make_user("s@x.com")
    mission = make_mission(owner)
    client = client_for(stranger)
    item = MapItem.objects.create(
        id=uuid.uuid4(), mission=mission, kind="point", geometry="{}", created_by="x",
        updated_by="x", created_at=1, updated_at=1,
    )  # fmt: skip
    overlay_id = uuid.uuid4()
    for operation in (
        op("PUT", "map_items", uuid.uuid4(), item_data(mission)),
        op("PUT", "map_items", item.id, item_data(mission)),
        op("PATCH", "map_items", item.id, {"name": "Mine"}),
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item.id, overlay_id)),
    ):
        refused(upload(client, [operation]), "forbidden_operation")
    item.refresh_from_db()
    assert item.name is None
    assert not Overlay.objects.exists()


def test_departing_member_gets_mission_departing():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item = MapItem.objects.create(
        id=uuid.uuid4(), mission=mission, kind="point", geometry="{}", created_by="x",
        updated_by="x", created_at=1, updated_at=1,
    )  # fmt: skip
    remove_member(mission, MissionMember.objects.get(user=member), force=False)
    client = client_for(member)
    for operation in (
        op("PUT", "map_items", uuid.uuid4(), item_data(mission)),
        op("PUT", "map_items", item.id, item_data(mission)),
        op("PATCH", "map_items", item.id, {"name": "Mine", "elevation_m": "high"}),
        op("PUT", "overlays", uuid.uuid4(), overlay_data(mission)),
        op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item.id, uuid.uuid4())),
    ):
        refused(upload(client, [operation]), "mission_departing", reason="removed")

    # Departing comes before "mission deleted".
    other = make_mission(owner, members=[member])
    delete_mission(other)
    res = upload(client, [op("PUT", "overlays", uuid.uuid4(), overlay_data(other))])
    refused(res, "mission_departing", reason="mission_deleted")


def test_cannot_move_item():
    owner = make_user("o@x.com")
    mission, elsewhere = make_mission(owner), make_mission(owner)
    item_id = uuid.uuid4()
    client = client_for(owner)
    assert upload(client, [op("PUT", "map_items", item_id, item_data(mission))]).status_code == 200
    moved = {"mission_id": str(elsewhere.id), "updated_at": now_ms()}
    refused(upload(client, [op("PATCH", "map_items", item_id, moved)]), "forbidden_operation")
    res = upload(client, [op("PUT", "map_items", item_id, item_data(elsewhere))])
    refused(res, "forbidden_operation")
    assert MapItem.objects.get(pk=item_id).mission == mission


def test_edit_after_delete_set_aside():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item_id = uuid.uuid4()
    assert (
        upload(client_for(owner), [op("PUT", "map_items", item_id, item_data(mission))]).status_code
        == 200
    )
    assert upload(client_for(owner), [op("DELETE", "map_items", item_id)]).status_code == 200

    edit = op("PATCH", "map_items", item_id, {"name": "Mine", "updated_at": now_ms()})
    res = upload(client_for(member), [edit])
    assert res.status_code == 200
    assert res.json() == {"set_aside": [{"index": 0, "reason": "row_deleted"}]}
    stored = SetAsideOperation.objects.get()
    assert stored.user == member
    assert stored.operation == edit
    assert not MapItem.objects.filter(pk=item_id).exists()


def test_put_into_deleted_mission_set_aside():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    gone = make_mission(owner)
    delete_mission(gone)  # no other members: deleted for good
    operations = [
        op("PUT", "map_items", uuid.uuid4(), item_data(gone)),
        op("PUT", "overlays", uuid.uuid4(), overlay_data(mission)),
    ]
    res = upload(client_for(owner), operations)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 0, "reason": "mission_deleted"}]}
    assert SetAsideOperation.objects.get().mission_id == gone.id
    assert not MapItem.objects.exists()
    assert Overlay.objects.count() == 1


def test_field_by_field():
    a, b = make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(a, members=[b])
    item_id = uuid.uuid4()
    client_a, client_b = client_for(a), client_for(b)
    assert (
        upload(client_a, [op("PUT", "map_items", item_id, item_data(mission, t=100))]).status_code
        == 200
    )
    assert (
        upload(
            client_a, [op("PATCH", "map_items", item_id, {"name": "A", "updated_at": 300})]
        ).status_code
        == 200
    )
    res = upload(
        client_b,
        [op("PATCH", "map_items", item_id, {"name": "B", "notes": "B's", "updated_at": 200})],
    )
    assert res.status_code == 200
    item = MapItem.objects.get(pk=item_id)
    assert item.name == "A"
    assert item.notes == "B's"
    assert item.updated_at == 300


def test_older_edit_that_writes_nothing_keeps_updated_by():
    a, b = make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(a, members=[b])
    item_id = uuid.uuid4()
    assert (
        upload(
            client_for(a), [op("PUT", "map_items", item_id, item_data(mission, t=300))]
        ).status_code
        == 200
    )
    res = upload(
        client_for(b), [op("PATCH", "map_items", item_id, {"name": "B", "updated_at": 200})]
    )
    assert res.status_code == 200
    item = MapItem.objects.get(pk=item_id)
    assert (item.name, item.updated_by) == ("Bridge", a.public_id)


def test_overlay_create_edit():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    overlay_id = uuid.uuid4()
    res = upload(
        client_for(member), [op("PUT", "overlays", overlay_id, overlay_data(mission, t=1000))]
    )
    assert res.status_code == 200, res.json()
    overlay = Overlay.objects.get(pk=overlay_id)
    assert (overlay.name, overlay.sort_order, overlay.created_by) == (
        "Phase 1",
        0,
        member.public_id,
    )
    t = now_ms()
    res = upload(
        client_for(owner),
        [op("PATCH", "overlays", overlay_id, {"name": "Phase 2", "updated_at": t})],
    )
    assert res.status_code == 200
    overlay.refresh_from_db()
    assert (overlay.name, overlay.updated_at, overlay.created_by) == (
        "Phase 2",
        t,
        member.public_id,
    )


@pytest.mark.parametrize(
    "bad", [{"sort_order": 2**31}, {"sort_order": "first"}, {"name": None}, {"name": "x" * 257}]
)
def test_invalid_overlay_data(bad):
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    res = upload(
        client_for(owner), [op("PUT", "overlays", uuid.uuid4(), overlay_data(mission, **bad))]
    )
    refused(res, "invalid_operation")


def test_duplicate_overlay_names_allowed():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    assert (
        upload(
            client_for(owner), [op("PUT", "overlays", uuid.uuid4(), overlay_data(mission))]
        ).status_code
        == 200
    )
    assert (
        upload(
            client_for(member), [op("PUT", "overlays", uuid.uuid4(), overlay_data(mission))]
        ).status_code
        == 200
    )
    assert list(Overlay.objects.values_list("name", flat=True)) == ["Phase 1", "Phase 1"]


def test_link_rules():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission, other = make_mission(owner, members=[member]), make_mission(owner)
    client = client_for(member)
    item_id, overlay_id, link_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    setup = [
        op("PUT", "map_items", item_id, item_data(mission)),
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
    ]
    assert upload(client, setup).status_code == 200

    # Created.
    res = upload(
        client, [op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, overlay_id))]
    )
    assert res.status_code == 200, res.json()
    link = MapItemOverlay.objects.get(pk=link_id)
    assert (link.map_item_id, link.overlay_id, link.mission_id) == (item_id, overlay_id, mission.id)

    # The same pair under a new id: accepted, not stored.
    res = upload(
        client,
        [op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item_id, overlay_id))],
    )
    assert res.status_code == 200
    assert res.json() == {"set_aside": []}
    assert MapItemOverlay.objects.count() == 1

    # A deleted overlay: set aside, the rest of the batch applies.
    gone_overlay = uuid.uuid4()
    new_item = uuid.uuid4()
    res = upload(
        client,
        [
            op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item_id, gone_overlay)),
            op("PUT", "map_items", new_item, item_data(mission)),
        ],
    )
    assert res.status_code == 200
    assert res.json() == {"set_aside": [{"index": 0, "reason": "linked_row_deleted"}]}
    assert SetAsideOperation.objects.get().mission_id == mission.id
    assert MapItem.objects.filter(pk=new_item).exists()
    assert MapItemOverlay.objects.count() == 1

    # An item in another mission: refused.
    foreign = MapItem.objects.create(
        id=uuid.uuid4(), mission=other, kind="point", geometry="{}", created_by="x",
        updated_by="x", created_at=1, updated_at=1,
    )  # fmt: skip
    res = upload(
        client,
        [op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, foreign.id, overlay_id))],
    )
    refused(res, "forbidden_operation")
    # ...even when the overlay is gone too: a link across missions is never a race.
    res = upload(
        client,
        [
            op(
                "PUT",
                "map_item_overlays",
                uuid.uuid4(),
                link_data(mission, foreign.id, gone_overlay),
            )
        ],
    )
    refused(res, "forbidden_operation")

    # An existing link can't move or change its item.
    moved = link_data(other, item_id, overlay_id)
    refused(
        upload(client_for(owner), [op("PUT", "map_item_overlays", link_id, moved)]),
        "forbidden_operation",
    )
    res = upload(
        client, [op("PATCH", "map_item_overlays", link_id, {"map_item_id": str(new_item)})]
    )
    refused(res, "forbidden_operation")
    assert MapItemOverlay.objects.get(pk=link_id).map_item_id == item_id

    # A link in a mission the user isn't in, whose item and overlay are there too: refused.
    stranger = make_user("s@x.com")
    res = upload(
        client_for(stranger),
        [op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item_id, overlay_id))],
    )
    refused(res, "forbidden_operation")


@pytest.mark.parametrize("missing", ["mission_id", "map_item_id", "overlay_id", "created_at"])
def test_put_needs_required_link_columns(missing):
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    data = link_data(mission, uuid.uuid4(), uuid.uuid4())
    del data[missing]
    refused(
        upload(client_for(owner), [op("PUT", "map_item_overlays", uuid.uuid4(), data)]),
        "invalid_operation",
    )


def test_item_and_link_in_one_batch():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, overlay_id, link_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    batch = [
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_items", item_id, item_data(mission)),
        op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, overlay_id)),
    ]
    client = client_for(owner)
    res = upload(client, batch)
    assert res.status_code == 200, res.json()
    res = upload(client, batch)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    assert (MapItem.objects.count(), Overlay.objects.count(), MapItemOverlay.objects.count()) == (
        1,
        1,
        1,
    )


def test_patch_of_missing_link_or_overlay_set_aside():
    owner = make_user("o@x.com")
    make_mission(owner)
    res = upload(
        client_for(owner),
        [
            op("PATCH", "overlays", uuid.uuid4(), {"name": "x"}),
            op("PATCH", "map_item_overlays", uuid.uuid4(), {"created_at": 1}),
        ],
    )
    assert res.status_code == 200
    assert [s["reason"] for s in res.json()["set_aside"]] == ["row_deleted", "row_deleted"]


def test_map_data_schema():
    from drf_spectacular.generators import SchemaGenerator

    schemas = SchemaGenerator().get_schema(request=None, public=True)["components"]["schemas"]
    assert set(schemas["MapItemPutDataRequest"]["required"]) == {
        "mission_id", "kind", "geometry", "created_at", "updated_at",
    }  # fmt: skip
    assert set(schemas["OverlayPutDataRequest"]["required"]) == {
        "mission_id", "name", "sort_order", "created_at", "updated_at",
    }  # fmt: skip
    assert set(schemas["MapItemOverlayPutDataRequest"]["required"]) == {
        "mission_id", "map_item_id", "overlay_id", "created_at",
    }  # fmt: skip
    for component in (
        "MapItemPatchDataRequest",
        "OverlayPatchDataRequest",
        "MapItemOverlayPatchDataRequest",
    ):
        assert "required" not in schemas[component]
    assert "created_by" not in schemas["MapItemPutDataRequest"]["properties"]


def test_infinite_number_in_set_aside_operation_is_refused():
    # jsonb can't hold an infinite number, so a set-aside copy would fail with a 500 forever.
    owner = make_user("o@x.com")
    body = json.dumps({"operations": [op("PATCH", "overlays", uuid.uuid4(), {"future": 1})]})
    body = body.replace('"future": 1', '"future": -1E400')
    res = client_for(owner).post("/api/v1/sync/upload/", body, content_type="application/json")
    assert res.status_code == 422
    assert res.json()["code"] == "invalid_operation"
    assert RefusedUpload.objects.get().body == body
    assert not SetAsideOperation.objects.exists()


def test_duplicate_link_id_is_an_alias_of_the_existing_link():
    from missions.models import MapItemOverlayAlias, MissionEvent

    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item_id, overlay_id, first_id, dup_id = (uuid.uuid4() for _ in range(4))
    setup = [
        op("PUT", "map_items", item_id, item_data(mission)),
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_item_overlays", first_id, link_data(mission, item_id, overlay_id)),
    ]
    assert upload(client_for(owner), setup).status_code == 200

    # The member linked the same pair offline under their own id.
    duplicate = [op("PUT", "map_item_overlays", dup_id, link_data(mission, item_id, overlay_id))]
    client = client_for(member)
    events_before = MissionEvent.objects.count()
    for _ in range(2):  # the retry is a no-op too
        res = upload(client, duplicate)
        assert res.status_code == 200, res.json()
        assert res.json() == {"set_aside": []}
        assert list(MapItemOverlay.objects.values_list("pk", flat=True)) == [first_id]
        assert MapItemOverlayAlias.objects.get().link_id == first_id
    assert MissionEvent.objects.count() == events_before

    # A PATCH of the alias id repeating the link is accepted, one that changes it refused.
    res = upload(client, [op("PATCH", "map_item_overlays", dup_id, {"created_at": 1})])
    assert res.status_code == 200, res.json()
    other_item = uuid.uuid4()
    res = upload(client, [op("PUT", "map_items", other_item, item_data(mission))])
    assert res.status_code == 200
    res = upload(
        client, [op("PATCH", "map_item_overlays", dup_id, {"map_item_id": str(other_item)})]
    )
    refused(res, "forbidden_operation")

    # The member removes the item from the overlay with their own id: the link goes.
    res = upload(client, [op("DELETE", "map_item_overlays", dup_id)])
    assert res.status_code == 200, res.json()
    assert not MapItemOverlay.objects.exists()
    assert not MapItemOverlayAlias.objects.exists()
    deleted = MissionEvent.objects.filter(subject="map_item_overlay", action="deleted")
    assert list(deleted.values_list("subject_id", "actor_public_id")) == [
        (str(first_id), member.public_id)
    ]
    # Deleting either id again is a no-op.
    for link_id in (dup_id, first_id):
        assert upload(client, [op("DELETE", "map_item_overlays", link_id)]).status_code == 200
    assert deleted.count() == 1


def make_item(mission, name=None, t=1):
    return MapItem.objects.create(
        id=uuid.uuid4(), mission=mission, kind="point", geometry="{}", name=name,
        created_by="x", updated_by="x", created_at=t, updated_at=t,
    )  # fmt: skip


def test_put_of_deleted_item_is_set_aside():
    a, b = make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(a, members=[b])
    item = make_item(mission)
    assert upload(client_for(b), [op("DELETE", "map_items", item.id)]).status_code == 200

    overlay_id = uuid.uuid4()
    operations = [
        op("PUT", "map_items", item.id, item_data(mission)),
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
    ]
    res = upload(client_for(a), operations)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 0, "reason": "row_deleted"}]}
    assert not MapItem.objects.filter(pk=item.id).exists()
    assert Overlay.objects.filter(pk=overlay_id).exists()
    stored = SetAsideOperation.objects.get()
    assert (stored.reason, stored.mission_id) == ("row_deleted", mission.id)


def test_put_of_deleted_overlay_and_link_are_set_aside():
    a, b = make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(a, members=[b])
    item = make_item(mission)
    overlay_id, link_id = uuid.uuid4(), uuid.uuid4()
    setup = [
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_item_overlays", link_id, link_data(mission, item.id, overlay_id)),
    ]
    assert upload(client_for(a), setup).status_code == 200
    # The link goes first so the overlay's DELETE doesn't cascade it.
    deletes = [op("DELETE", "map_item_overlays", link_id), op("DELETE", "overlays", overlay_id)]
    assert upload(client_for(b), deletes).status_code == 200

    res = upload(client_for(a), [setup[1], setup[0]])
    assert res.status_code == 200, res.json()
    assert res.json() == {
        "set_aside": [{"index": 0, "reason": "row_deleted"}, {"index": 1, "reason": "row_deleted"}]
    }
    assert not Overlay.objects.exists()
    assert not MapItemOverlay.objects.exists()
    stored = SetAsideOperation.objects.all()
    assert {(s.reason, s.mission_id) for s in stored} == {("row_deleted", mission.id)}
    assert stored.count() == 2


def test_put_of_deleted_alias_id_is_set_aside():
    from missions.models import MapItemOverlayAlias

    a, b = make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(a, members=[b])
    item = make_item(mission)
    overlay_id, link_id, alias_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    pair = link_data(mission, item.id, overlay_id)
    setup = [
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_item_overlays", link_id, pair),
    ]
    assert upload(client_for(a), setup).status_code == 200
    alias = [op("PUT", "map_item_overlays", alias_id, pair)]
    assert upload(client_for(b), alias).status_code == 200
    assert MapItemOverlayAlias.objects.filter(pk=alias_id).exists()
    assert upload(client_for(a), [op("DELETE", "map_item_overlays", link_id)]).status_code == 200

    res = upload(client_for(b), alias)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 0, "reason": "row_deleted"}]}
    assert not MapItemOverlay.objects.exists()
    assert SetAsideOperation.objects.get().mission_id == mission.id


def test_non_member_put_of_deleted_id_is_forbidden():
    """A deleted id isn't revealed (row_deleted) to someone outside the live mission."""
    owner, stranger = make_user("o@x.com"), make_user("s@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    assert upload(client_for(owner), [op("DELETE", "map_items", item.id)]).status_code == 200

    res = upload(client_for(stranger), [op("PUT", "map_items", item.id, item_data(mission))])
    refused(res, "forbidden_operation")
    assert RefusedUpload.objects.get().code == "forbidden_operation"
    assert not SetAsideOperation.objects.exists()
    assert not MapItem.objects.filter(pk=item.id).exists()


def test_delete_then_put_same_batch():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    operations = [
        op("DELETE", "map_items", item.id),
        op("PUT", "map_items", item.id, item_data(mission)),
    ]
    res = upload(client_for(owner), operations)
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": [{"index": 1, "reason": "row_deleted"}]}
    assert not MapItem.objects.filter(pk=item.id).exists()


def test_departing_put_of_deleted_row_gets_mission_departing():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item = make_item(mission)
    assert upload(client_for(owner), [op("DELETE", "map_items", item.id)]).status_code == 200
    remove_member(mission, MissionMember.objects.get(user=member), force=False)
    res = upload(client_for(member), [op("PUT", "map_items", item.id, item_data(mission))])
    refused(res, "mission_departing", reason="removed")


def test_owner_other_device_child_delete_on_soft_deleted_mission_is_set_aside():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item, other = make_item(mission), make_item(mission)
    remove_member(mission, MissionMember.objects.get(user=member), force=False)
    delete_mission(mission)
    mission.refresh_from_db()
    assert mission.deleted_at is not None

    operations = [
        op("DELETE", "map_items", item.id),
        op("PATCH", "map_items", other.id, {"name": "Late", "updated_at": now_ms()}),
    ]
    res = upload(client_for(owner), operations)
    assert res.status_code == 200, res.json()
    assert res.json() == {
        "set_aside": [
            {"index": 0, "reason": "mission_deleted"},
            {"index": 1, "reason": "mission_deleted"},
        ]
    }
    assert MapItem.objects.filter(pk__in=[item.id, other.id]).count() == 2
    assert {s.mission_id for s in SetAsideOperation.objects.all()} == {mission.id}


def test_concurrent_create_applies_as_edit(monkeypatch):
    from missions.upload import ChildHandler, MapItemHandler

    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission, name="Old", t=1000)
    calls = []

    def locked(self, id):
        calls.append(id)
        if len(calls) == 1:
            return None, None  # another upload inserts the row after this read
        return ChildHandler._locked(self, id)

    monkeypatch.setattr(MapItemHandler, "_locked", locked)
    data = item_data(mission, t=now_ms(), name="New")
    res = upload(client_for(owner), [op("PUT", "map_items", item.id, data)])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    item.refresh_from_db()
    assert item.name == "New"
    assert MapItem.objects.count() == 1


def test_pruned_id_put_creates():
    from missions.models import DeletedRow

    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    assert upload(client_for(owner), [op("DELETE", "map_items", item.id)]).status_code == 200
    DeletedRow.objects.filter(pk=item.id).delete()  # pruned after the retention period

    # The accepted risk: once pruned, a very late PUT brings the row back.
    res = upload(client_for(owner), [op("PUT", "map_items", item.id, item_data(mission))])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    assert MapItem.objects.filter(pk=item.id).exists()


@pytest.mark.parametrize("handler_name", ["MapItemHandler", "MapItemOverlayHandler"])
def test_integrity_error_after_insert_is_not_retried(monkeypatch, handler_name):
    """Only the insert's own IntegrityError is a create race; one from the event log isn't."""
    from django.db import IntegrityError

    from missions import upload as upload_module

    handler_class = getattr(upload_module, handler_name)
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    overlay = Overlay.objects.create(
        id=uuid.uuid4(), mission=mission, name="Phase 1", sort_order=0,
        created_by="x", created_at=1, updated_at=1,
    )  # fmt: skip
    calls = []

    def log(self, *args, **kwargs):
        raise IntegrityError("not a create race")

    def locked(self, id):
        calls.append(id)
        return upload_module.ChildHandler._locked(self, id)

    monkeypatch.setattr(handler_class, "log", log)
    monkeypatch.setattr(handler_class, "_locked", locked)
    if handler_name == "MapItemHandler":
        operation = op("PUT", "map_items", uuid.uuid4(), item_data(mission))
    else:
        operation = op(
            "PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item.id, overlay.id)
        )
    with pytest.raises(IntegrityError, match="not a create race"):
        upload(client_for(owner), [operation])
    assert len(calls) == 1


def test_concurrent_alias_create_applies_as_repeat(monkeypatch):
    from missions.models import MapItemOverlayAlias
    from missions.upload import MapItemOverlayHandler

    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    overlay_id, link_id, alias_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    pair = link_data(mission, item.id, overlay_id)
    setup = [
        op("PUT", "overlays", overlay_id, overlay_data(mission)),
        op("PUT", "map_item_overlays", link_id, pair),
    ]
    assert upload(client_for(owner), setup).status_code == 200
    # Another upload records the same alias after this upload's read.
    MapItemOverlayAlias.objects.create(id=alias_id, link_id=link_id)
    real = MapItemOverlayHandler._locked
    calls = []

    def locked(self, id):
        calls.append(id)
        if len(calls) == 1:
            return None, None  # the alias isn't visible to this upload's first read
        return real(self, id)

    monkeypatch.setattr(MapItemOverlayHandler, "_locked", locked)
    res = upload(client_for(owner), [op("PUT", "map_item_overlays", alias_id, pair)])
    assert res.status_code == 200, res.json()
    assert res.json() == {"set_aside": []}
    assert len(calls) == 2
    assert MapItemOverlay.objects.count() == 1
    assert list(MapItemOverlayAlias.objects.values_list("pk", "link_id")) == [(alias_id, link_id)]


def test_second_create_race_reraises(monkeypatch):
    from django.db import IntegrityError

    from missions.upload import MapItemHandler

    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = make_item(mission)
    monkeypatch.setattr(MapItemHandler, "_locked", lambda self, id: (None, None))
    with pytest.raises(IntegrityError):
        upload(client_for(owner), [op("PUT", "map_items", item.id, item_data(mission))])
