import uuid
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from core.models import SiteSettings
from missions import deleted_rows
from missions.lifecycle import acknowledge_departure, delete_mission
from missions.models import (
    DeletedRow,
    MapItem,
    MapItemOverlay,
    MapItemOverlayAlias,
    Mission,
    MissionDeparture,
    MissionMember,
    Overlay,
)

from .conftest import client_for, make_mission, make_user, upload
from .test_upload_map_data import item_data, link_data, op, overlay_data

pytestmark = pytest.mark.django_db


def seed_item_with_links(owner, mission, links=1):
    """An item linked to `links` overlays, created through the upload endpoint."""
    item_id = uuid.uuid4()
    operations = [op("PUT", "map_items", item_id, item_data(mission))]
    link_ids = []
    for _ in range(links):
        overlay_id, link_id = uuid.uuid4(), uuid.uuid4()
        operations += [
            op("PUT", "overlays", overlay_id, overlay_data(mission)),
            op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, overlay_id)),
        ]
        link_ids.append(link_id)
    assert upload(client_for(owner), operations).status_code == 200
    return item_id, link_ids


def test_upload_delete_records_item():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, _ = seed_item_with_links(owner, mission, links=0)
    assert upload(client_for(owner), [op("DELETE", "map_items", item_id)]).status_code == 200
    row = DeletedRow.objects.get(id=item_id)
    assert row.table == "map_items"
    assert row.mission_id == mission.id


def test_item_delete_records_cascaded_links():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, link_ids = seed_item_with_links(owner, mission, links=2)
    assert upload(client_for(owner), [op("DELETE", "map_items", item_id)]).status_code == 200
    recorded = DeletedRow.objects.filter(table="map_item_overlays")
    assert {row.id for row in recorded} == set(link_ids)


def test_alias_recorded_when_link_deleted():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, [link_id] = seed_item_with_links(owner, mission)
    link = MapItemOverlay.objects.get(pk=link_id)
    alias = MapItemOverlayAlias.objects.create(id=uuid.uuid4(), link=link)
    assert (
        upload(client_for(owner), [op("DELETE", "map_item_overlays", link_id)]).status_code == 200
    )
    row = DeletedRow.objects.get(id=alias.id)
    assert row.table == "map_item_overlay_aliases"
    assert row.mission_id == mission.id


def test_soft_deleted_mission_not_recorded():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    seed_item_with_links(owner, mission)
    delete_mission(mission)
    assert Mission.objects.filter(pk=mission.pk).exists()
    assert not DeletedRow.objects.exists()


def test_fully_deleted_mission_collapses_to_one_entry():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, _ = seed_item_with_links(owner, mission, links=1)
    other_item, _ = seed_item_with_links(owner, mission, links=0)
    upload(client_for(owner), [op("DELETE", "map_items", other_item)])
    assert DeletedRow.objects.filter(mission_id=mission.id).count() >= 1
    Mission.objects.filter(pk=mission.pk).delete()
    row = DeletedRow.objects.get(mission_id=mission.id)
    assert row.id == mission.id
    assert row.table == "missions"
    assert not MapItem.objects.filter(pk=item_id).exists()


def seed_rows(mission, items, overlays=5):
    """`items` items each linked to every overlay, and one alias per link."""
    made = [
        MapItem(
            id=uuid.uuid4(),
            mission=mission,
            kind="point",
            geometry="{}",
            created_by="x",
            updated_by="x",
            created_at=1,
            updated_at=1,
        )  # fmt: skip
        for _ in range(items)
    ]
    MapItem.objects.bulk_create(made)
    layers = [
        Overlay(
            id=uuid.uuid4(),
            mission=mission,
            name="L",
            sort_order=0,
            created_by="x",
            created_at=1,
            updated_at=1,
        )  # fmt: skip
        for _ in range(overlays)
    ]
    Overlay.objects.bulk_create(layers)
    links = [
        MapItemOverlay(id=uuid.uuid4(), mission=mission, map_item=i, overlay=o, created_at=1)
        for i in made
        for o in layers
    ]
    MapItemOverlay.objects.bulk_create(links)
    MapItemOverlayAlias.objects.bulk_create(
        [MapItemOverlayAlias(id=uuid.uuid4(), link=link) for link in links]
    )


def delete_queries(items):
    owner = make_user(f"o{items}@x.com")
    mission = make_mission(owner)
    seed_rows(mission, items)
    with CaptureQueriesContext(connection) as captured:
        Mission.objects.filter(pk=mission.pk).delete()
    row = DeletedRow.objects.get(mission_id=mission.id)
    assert (row.id, row.table) == (mission.id, "missions")
    return len(captured), len(deleted_row_inserts(captured))


def test_full_mission_delete_cost_does_not_grow_with_children():
    small, small_inserts = delete_queries(5)
    large, large_inserts = delete_queries(20)
    assert (small_inserts, large_inserts) == (1, 1)  # only the mission's own entry
    assert large == small


def deleted_row_inserts(captured):
    return [q for q in captured if "INSERT" in q["sql"] and "missions_deleted_rows" in q["sql"]]


def child_entry_inserts(captured):
    """Inserts of entries for a mission's rows rather than the mission itself."""
    return [q for q in deleted_row_inserts(captured) if "'missions'" not in q["sql"]]


def test_upload_mission_delete_inserts_one_entry():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    seed_rows(mission, 10)
    with CaptureQueriesContext(connection) as captured:
        res = upload(client_for(owner), [op("DELETE", "missions", mission.id)])
    assert res.status_code == 200, res.json()
    assert not Mission.objects.filter(pk=mission.pk).exists()
    assert child_entry_inserts(captured) == []
    assert len(deleted_row_inserts(captured)) == 1
    assert list(DeletedRow.objects.values_list("pk", flat=True)) == [mission.id]


def test_last_departure_ack_inserts_no_child_entries():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    seed_rows(mission, 10)
    delete_mission(mission)
    MissionDeparture.objects.update(at=timezone.now() - timedelta(days=31))
    with CaptureQueriesContext(connection) as captured:
        acknowledge_departure(member, mission.id)
    assert not Mission.objects.filter(pk=mission.pk).exists()
    # The mission's own entry may be written twice (the empty-mission cleanup, then
    # acknowledge_departure's own delete); its rows get none.
    assert child_entry_inserts(captured) == []
    assert list(DeletedRow.objects.values_list("pk", flat=True)) == [mission.id]


def test_failed_mission_delete_leaves_child_deletes_recorded(monkeypatch):
    """A mission delete that fails part way mustn't stop later child deletes being recorded."""
    from django.db import transaction

    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item_id, _ = seed_item_with_links(owner, mission, links=0)

    def fail(*args, **kwargs):
        raise RuntimeError("delete failed")

    monkeypatch.setattr(deleted_rows, "collapse_mission", fail)
    with pytest.raises(RuntimeError), transaction.atomic():
        Mission.objects.get(pk=mission.pk).delete()
    monkeypatch.undo()
    assert MapItem.objects.filter(pk=item_id).exists()

    assert upload(client_for(owner), [op("DELETE", "map_items", item_id)]).status_code == 200
    assert DeletedRow.objects.filter(id=item_id, table="map_items").exists()


def test_last_departure_ack_records_mission():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    seed_item_with_links(owner, mission)
    delete_mission(mission)
    MissionDeparture.objects.update(at=timezone.now() - timedelta(days=31))
    acknowledge_departure(member, mission.id)
    assert not Mission.objects.filter(pk=mission.pk).exists()
    row = DeletedRow.objects.get(mission_id=mission.id)
    assert (row.id, row.table) == (mission.id, "missions")


def test_account_purge_records_owned_missions():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    seed_item_with_links(owner, mission)
    owner.delete()
    row = DeletedRow.objects.get()
    assert (row.id, row.table, row.mission_id) == (mission.id, "missions", mission.id)
    assert not User.objects.filter(pk=owner.pk).exists()


def test_record_twice_is_harmless():
    row_id, mission_id = uuid.uuid4(), uuid.uuid4()
    deleted_rows.record("map_items", row_id, mission_id)
    deleted_rows.record("map_items", row_id, mission_id)
    assert DeletedRow.objects.filter(id=row_id).count() == 1
    assert deleted_rows.find(row_id).mission_id == mission_id
    assert deleted_rows.find(uuid.uuid4()) is None


def test_refused_batch_rolls_back_entry():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    item_id, _ = seed_item_with_links(owner, mission, links=0)
    assert MissionMember.objects.filter(mission=mission).count() == 2
    res = upload(
        client_for(member),
        [
            op("DELETE", "map_items", item_id),
            op("PATCH", "missions", mission.id, {"name": "Renamed"}),
        ],
    )
    assert res.status_code == 422, res.json()
    assert not DeletedRow.objects.filter(id=item_id).exists()
    assert MapItem.objects.filter(pk=item_id).exists()


def make_entry(age: timedelta) -> DeletedRow:
    return DeletedRow.objects.create(
        id=uuid.uuid4(), table="map_items", mission_id=uuid.uuid4(), deleted_at=timezone.now() - age
    )


def test_prune_removes_only_old_entries():
    old = make_entry(timedelta(days=400))
    edge = make_entry(timedelta(days=365) - timedelta(seconds=1))
    recent = make_entry(timedelta(days=10))
    assert deleted_rows.prune(365) == 1
    assert set(DeletedRow.objects.values_list("pk", flat=True)) == {edge.pk, recent.pk}
    assert not DeletedRow.objects.filter(pk=old.pk).exists()


def test_prune_removes_entry_just_past_cutoff():
    past = make_entry(timedelta(days=365, seconds=1))
    assert deleted_rows.prune(365) == 1
    assert not DeletedRow.objects.filter(pk=past.pk).exists()


def test_prune_command_uses_site_setting():
    SiteSettings(deleted_ids_retention_days=200).save()
    make_entry(timedelta(days=250))
    kept = make_entry(timedelta(days=150))
    out = StringIO()
    call_command("prune_deleted_rows", stdout=out)
    assert list(DeletedRow.objects.values_list("pk", flat=True)) == [kept.pk]
    assert "Pruned 1 deleted ids." in out.getvalue()
