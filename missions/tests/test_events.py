import time
import uuid

import pytest

from accounts.lifecycle import purge
from missions.events import ACTIONS, SUBJECTS
from missions.models import Mission, MissionEvent, MissionInvite, MissionMember

from .conftest import client_for, leave, make_mission, make_user, upload

pytestmark = pytest.mark.django_db

GEOMETRY = '{"type": "Point", "coordinates": [1.5, -2.0]}'
SIDC = "10031000001211000000"


def now_ms():
    return int(time.time() * 1000)


def op(kind, table, row_id, data=None):
    operation = {"op": kind, "type": table, "id": str(row_id)}
    if data is not None:
        operation["data"] = data
    return operation


def mission_data(name="Op", t=None):
    t = now_ms() if t is None else t
    return {"name": name, "created_at": t, "updated_at": t}


def item_data(mission, t=None, **extra):
    t = now_ms() if t is None else t
    data = {
        "mission_id": str(mission.id),
        "kind": "point",
        "geometry": GEOMETRY,
        "sidc": SIDC,
        "name": "Bridge",
        "notes": None,
        "style": None,
        "elevation_m": 12.5,
        "threat_range_m": None,
        "horizontal_range_m": None,
        "vertical_range_ft": None,
        "created_at": t,
        "updated_at": t,
    }
    return {**data, **extra}


def overlay_data(mission, name="Phase 1", t=None):
    t = now_ms() if t is None else t
    return {
        "mission_id": str(mission.id),
        "name": name,
        "sort_order": 0,
        "created_at": t,
        "updated_at": t,
    }


def link_data(mission, item_id, overlay_id, t=None):
    return {
        "mission_id": str(mission.id),
        "map_item_id": str(item_id),
        "overlay_id": str(overlay_id),
        "created_at": now_ms() if t is None else t,
    }


def ok(res):
    assert res.status_code == 200, res.json()
    return res.json()


def events_url(mission):
    return f"/api/v1/missions/{mission.id}/events/"


def new_events(after_id=0):
    return list(MissionEvent.objects.filter(id__gt=after_id).order_by("id"))


def last_id():
    row = MissionEvent.objects.order_by("-id").first()
    return row.id if row else 0


def make_item(client, mission, t=None, **extra):
    item_id = uuid.uuid4()
    ok(upload(client, [op("PUT", "map_items", item_id, item_data(mission, t, **extra))]))
    return item_id


def make_overlay(client, mission, name="Phase 1"):
    overlay_id = uuid.uuid4()
    ok(upload(client, [op("PUT", "overlays", overlay_id, overlay_data(mission, name))]))
    return overlay_id


def test_upload_logs_changes():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    t = now_ms() - 10_000
    item_id = make_item(client, mission, t=t)

    [created] = new_events()
    assert created.mission_id == mission.id
    assert (created.subject, created.action) == ("map_item", "created")
    assert created.subject_id == str(item_id)
    assert created.actor_public_id == owner.public_id
    assert created.occurred_at == t
    assert created.subject_name == "Bridge"
    assert created.item_kind == "point"
    assert created.sidc == SIDC
    assert created.fields == [
        "kind",
        "geometry",
        "sidc",
        "name",
        "notes",
        "style",
        "elevation_m",
        "threat_range_m",
        "horizontal_range_m",
        "vertical_range_ft",
    ]
    assert created.values["geometry"] == GEOMETRY
    assert created.values["elevation_m"] == 12.5
    assert created.values["notes"] is None

    mark = last_id()
    moved = '{"type": "Point", "coordinates": [3, 4]}'
    ok(
        upload(
            client, [op("PATCH", "map_items", item_id, {"geometry": moved, "updated_at": t + 1})]
        )
    )
    [updated] = new_events(mark)
    assert updated.action == "updated"
    assert updated.fields == ["geometry"]
    assert updated.values == {"geometry": moved}
    assert updated.occurred_at == t + 1
    assert (updated.subject_name, updated.item_kind, updated.sidc) == ("Bridge", "point", SIDC)

    mark = last_id()
    ok(upload(client, [op("DELETE", "map_items", item_id)]))
    [deleted] = new_events(mark)
    assert deleted.action == "deleted"
    assert (deleted.subject_name, deleted.item_kind, deleted.sidc) == ("Bridge", "point", SIDC)
    assert deleted.fields == []

    mark = last_id()
    ok(upload(client, [op("DELETE", "map_items", item_id)]))  # retry: already gone
    assert new_events(mark) == []


def test_nothing_logged_when_nothing_changed():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(owner)
    t = now_ms() - 10_000
    item_id = make_item(client, mission, t=t)
    mark = last_id()

    # Refused batch (bad geometry).
    res = upload(client, [op("PUT", "map_items", uuid.uuid4(), item_data(mission, geometry="{"))])
    assert res.status_code == 422
    # Set aside: PATCH of a row that is gone.
    body = ok(upload(client, [op("PATCH", "map_items", uuid.uuid4(), {"name": "X"})]))
    assert body["set_aside"]
    # Every column loses to a newer edit.
    ok(upload(client, [op("PATCH", "map_items", item_id, {"name": "Old", "updated_at": t - 5})]))
    # A PUT that repeats an item with an older edit time writes nothing.
    ok(upload(client, [op("PUT", "map_items", item_id, item_data(mission, t=t - 5))]))
    # A member touching only updated_at.
    ok(upload(client_for(member), [op("PATCH", "missions", mission.id, {"updated_at": now_ms()})]))
    assert new_events(mark) == []


def test_batch_rollback_logs_nothing():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    mark = last_id()
    res = upload(
        client_for(owner),
        [
            op("PUT", "map_items", uuid.uuid4(), item_data(mission)),
            op("PUT", "overlays", uuid.uuid4(), overlay_data(mission)),
            op("PATCH", "missions", mission.id, {"name": "Renamed", "updated_at": now_ms()}),
            op("PUT", "map_items", uuid.uuid4(), item_data(mission, geometry="not json")),
        ],
    )
    assert res.status_code == 422
    assert new_events(mark) == []


def test_link_event_names():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    item_id = make_item(client, mission)
    overlay_id = make_overlay(client, mission)
    link_id = uuid.uuid4()
    mark = last_id()
    ok(
        upload(
            client,
            [op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, overlay_id))],
        )
    )
    [created] = new_events(mark)
    assert (created.subject, created.action) == ("map_item_overlay", "created")
    assert created.subject_id == str(link_id)
    assert created.subject_name == "Bridge → Phase 1"
    assert created.fields == ["map_item_id", "overlay_id"]
    assert created.values == {"map_item_id": str(item_id), "overlay_id": str(overlay_id)}

    mark = last_id()
    # A repeat of the link, and the same pair under another id: nothing new happened.
    ok(
        upload(
            client,
            [op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, overlay_id))],
        )
    )
    ok(
        upload(
            client,
            [op("PUT", "map_item_overlays", uuid.uuid4(), link_data(mission, item_id, overlay_id))],
        )
    )
    assert new_events(mark) == []

    ok(upload(client, [op("DELETE", "map_item_overlays", link_id)]))
    [deleted] = new_events(mark)
    assert deleted.action == "deleted"
    assert deleted.subject_name == "Bridge → Phase 1"


def invite(client, mission, public_id):
    url = f"/api/v1/missions/{mission.id}/invites/"
    return client.post(url, {"public_id": public_id}, format="json")


def test_membership_events():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner)
    oc, ac, bc = client_for(owner), client_for(a), client_for(b)

    assert invite(oc, mission, a.public_id).status_code == 201
    [sent] = new_events()
    invite_id = MissionInvite.objects.get(invited_user=a).pk
    assert (sent.subject, sent.action, sent.subject_id) == ("invite", "sent", str(invite_id))
    assert (sent.actor_public_id, sent.target_public_id) == (owner.public_id, a.public_id)

    mark = last_id()
    assert ac.post(f"/api/v1/invites/{invite_id}/accept/").status_code == 200
    accepted, joined = new_events(mark)
    assert (accepted.subject, accepted.action) == ("invite", "accepted")
    assert accepted.subject_id == str(invite_id)
    assert accepted.actor_public_id == a.public_id
    assert (joined.subject, joined.action) == ("member", "joined")
    assert joined.subject_id == a.public_id
    assert (joined.actor_public_id, joined.target_public_id) == (a.public_id, a.public_id)

    invite(oc, mission, b.public_id)
    invite_id = MissionInvite.objects.get(invited_user=b).pk
    mark = last_id()
    assert bc.post(f"/api/v1/invites/{invite_id}/decline/").status_code == 204
    [declined] = new_events(mark)
    assert (declined.action, declined.actor_public_id) == ("declined", b.public_id)
    assert declined.target_public_id == b.public_id

    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    invite(ac, mission, b.public_id)
    invite_id = MissionInvite.objects.get(invited_user=b).pk
    mark = last_id()
    assert oc.delete(f"/api/v1/missions/{mission.id}/invites/{invite_id}/").status_code == 204
    [cancelled] = new_events(mark)
    assert (cancelled.action, cancelled.actor_public_id) == ("cancelled", owner.public_id)
    assert (cancelled.subject_id, cancelled.target_public_id) == (str(invite_id), b.public_id)

    mark = last_id()
    assert leave(a, mission).status_code == 204
    [left] = new_events(mark)
    assert (left.subject, left.action, left.subject_id) == ("member", "left", a.public_id)
    assert (left.actor_public_id, left.target_public_id) == (a.public_id, a.public_id)

    MissionMember.objects.create(mission=mission, user=a)
    MissionMember.objects.create(mission=mission, user=b)
    mark = last_id()
    url = f"/api/v1/missions/{mission.id}/members/"
    assert oc.post(f"{url}{a.public_id}/remove/", {}, format="json").status_code == 204
    assert oc.post(f"{url}{b.public_id}/remove/", {"force": True}, format="json").status_code == 204
    removed, forced = new_events(mark)
    assert (removed.action, removed.subject_id, removed.target_public_id) == (
        "removed",
        a.public_id,
        a.public_id,
    )
    assert removed.actor_public_id == owner.public_id
    assert (forced.action, forced.subject_id) == ("force_removed", b.public_id)

    MissionMember.objects.create(mission=mission, user=b)
    mark = last_id()
    ok(upload(oc, [op("DELETE", "missions", mission.id)]))
    [deleted] = new_events(mark)
    assert (deleted.subject, deleted.action) == ("mission", "deleted")
    assert (deleted.subject_id, deleted.subject_name) == (str(mission.id), "Op")
    assert deleted.actor_public_id == owner.public_id


def test_owner_delete_ignores_children_and_logs_the_mission():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(owner)
    item_id = make_item(client, mission)
    mark = last_id()
    ok(upload(client, [op("DELETE", "map_items", item_id), op("DELETE", "missions", mission.id)]))
    [deleted] = new_events(mark)
    assert (deleted.subject, deleted.action) == ("mission", "deleted")


def test_owner_purge_logs_mission_deleted():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    owner_pid = owner.public_id
    mark = last_id()
    assert purge(owner) is True
    [deleted] = new_events(mark)
    assert (deleted.subject, deleted.action, deleted.mission_id) == (
        "mission",
        "deleted",
        mission.id,
    )
    assert deleted.actor_public_id == owner_pid


def test_hard_deleted_mission_takes_its_events():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    make_item(client_for(owner), mission)
    ok(upload(client_for(owner), [op("DELETE", "missions", mission.id)]))
    assert not MissionEvent.objects.filter(mission_id=mission.id).exists()


# One driver per row of the spec's subject/action table. Each performs the action through its
# real endpoint (or upload op) and returns the event's expected subject_id.


def _setup():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    return owner, member, other, mission


def _invite_other(owner, other, mission):
    assert invite(client_for(owner), mission, other.public_id).status_code == 201
    return MissionInvite.objects.get(invited_user=other)


def drive_mission_created(owner, member, other, mission):
    mission_id = uuid.uuid4()
    ok(upload(client_for(owner), [op("PUT", "missions", mission_id, mission_data())]))
    return str(mission_id)


def drive_mission_updated(owner, member, other, mission):
    data = {"name": "Renamed", "updated_at": now_ms()}
    ok(upload(client_for(owner), [op("PATCH", "missions", mission.id, data)]))
    return str(mission.id)


def drive_mission_deleted(owner, member, other, mission):
    ok(upload(client_for(owner), [op("DELETE", "missions", mission.id)]))
    return str(mission.id)


def drive_map_item_created(owner, member, other, mission):
    return str(make_item(client_for(member), mission))


def drive_map_item_updated(owner, member, other, mission):
    item_id = make_item(client_for(owner), mission, t=now_ms() - 1000)
    ok(upload(client_for(member), [op("PATCH", "map_items", item_id, {"name": "Ford"})]))
    return str(item_id)


def drive_map_item_deleted(owner, member, other, mission):
    item_id = make_item(client_for(owner), mission)
    ok(upload(client_for(member), [op("DELETE", "map_items", item_id)]))
    return str(item_id)


def drive_overlay_created(owner, member, other, mission):
    return str(make_overlay(client_for(member), mission))


def drive_overlay_updated(owner, member, other, mission):
    overlay_id = uuid.uuid4()
    data = overlay_data(mission, t=now_ms() - 1000)
    ok(upload(client_for(owner), [op("PUT", "overlays", overlay_id, data)]))
    ok(upload(client_for(member), [op("PATCH", "overlays", overlay_id, {"name": "Phase 2"})]))
    return str(overlay_id)


def drive_overlay_deleted(owner, member, other, mission):
    overlay_id = make_overlay(client_for(owner), mission)
    ok(upload(client_for(member), [op("DELETE", "overlays", overlay_id)]))
    return str(overlay_id)


def drive_map_item_overlay_created(owner, member, other, mission):
    client = client_for(member)
    item_id, overlay_id = make_item(client, mission), make_overlay(client, mission)
    link_id = uuid.uuid4()
    data = link_data(mission, item_id, overlay_id)
    ok(upload(client, [op("PUT", "map_item_overlays", link_id, data)]))
    return str(link_id)


def drive_map_item_overlay_deleted(owner, member, other, mission):
    link_id = drive_map_item_overlay_created(owner, member, other, mission)
    ok(upload(client_for(member), [op("DELETE", "map_item_overlays", link_id)]))
    return link_id


def drive_invite_sent(owner, member, other, mission):
    return str(_invite_other(owner, other, mission).pk)


def drive_invite_accepted(owner, member, other, mission):
    invite_id = _invite_other(owner, other, mission).pk
    assert client_for(other).post(f"/api/v1/invites/{invite_id}/accept/").status_code == 200
    return str(invite_id)


def drive_invite_declined(owner, member, other, mission):
    invite_id = _invite_other(owner, other, mission).pk
    assert client_for(other).post(f"/api/v1/invites/{invite_id}/decline/").status_code == 204
    return str(invite_id)


def drive_invite_cancelled(owner, member, other, mission):
    invite_id = _invite_other(owner, other, mission).pk
    url = f"/api/v1/missions/{mission.id}/invites/{invite_id}/"
    assert client_for(owner).delete(url).status_code == 204
    return str(invite_id)


def _request_other(other, mission):
    from missions.models import MissionJoinRequest

    response = client_for(other).post(
        "/api/v1/join-requests/", {"code": mission.join_code}, format="json"
    )
    assert response.status_code == 201
    return MissionJoinRequest.objects.get(mission=mission, user=other).pk


def drive_join_request_sent(owner, member, other, mission):
    return str(_request_other(other, mission))


def drive_join_request_accepted(owner, member, other, mission):
    request_id = _request_other(other, mission)
    url = f"/api/v1/missions/{mission.id}/join-requests/{request_id}/approve/"
    assert client_for(owner).post(url).status_code == 200
    return str(request_id)


def drive_join_request_declined(owner, member, other, mission):
    request_id = _request_other(other, mission)
    url = f"/api/v1/missions/{mission.id}/join-requests/{request_id}/decline/"
    assert client_for(owner).post(url).status_code == 204
    return str(request_id)


def drive_join_request_cancelled(owner, member, other, mission):
    request_id = _request_other(other, mission)
    assert client_for(other).delete(f"/api/v1/join-requests/{request_id}/").status_code == 204
    return str(request_id)


def drive_member_joined(owner, member, other, mission):
    drive_invite_accepted(owner, member, other, mission)
    return other.public_id


def drive_member_account_deleted(owner, member, other, mission):
    pid = member.public_id
    assert purge(member) is True
    return pid


def drive_member_left(owner, member, other, mission):
    assert leave(member, mission).status_code == 204
    return member.public_id


def _remove(owner, member, mission, force):
    url = f"/api/v1/missions/{mission.id}/members/{member.public_id}/remove/"
    assert client_for(owner).post(url, {"force": force}, format="json").status_code == 204
    return member.public_id


def drive_member_removed(owner, member, other, mission):
    return _remove(owner, member, mission, force=False)


def drive_member_force_removed(owner, member, other, mission):
    return _remove(owner, member, mission, force=True)


def drive_member_callsign_changed(owner, member, other, mission):
    member.preferred_callsign = "VIPER"
    member.save()
    return member.public_id


TABLE_ROWS = [(subject, action) for subject in SUBJECTS for action in ACTIONS[subject]]


def test_constants_match_the_spec_table():
    assert ACTIONS == {
        "mission": ("created", "updated", "deleted"),
        "map_item": ("created", "updated", "deleted"),
        "overlay": ("created", "updated", "deleted"),
        "map_item_overlay": ("created", "deleted"),
        "invite": ("sent", "accepted", "declined", "cancelled"),
        "join_request": ("sent", "accepted", "declined", "cancelled"),
        "member": (
            "joined",
            "left",
            "removed",
            "force_removed",
            "account_deleted",
            "callsign_changed",
        ),
    }


@pytest.mark.parametrize(("subject", "action"), TABLE_ROWS)
def test_every_action_is_logged(subject, action):
    owner, member, other, mission = _setup()
    driver = globals()[f"drive_{subject}_{action}"]
    mark = last_id()
    subject_id = driver(owner, member, other, mission)
    matching = [
        e
        for e in new_events(mark)
        if (e.subject, e.action, e.subject_id) == (subject, action, subject_id)
    ]
    assert len(matching) == 1


def test_overlay_and_mission_events():
    owner = make_user("o@x.com")
    client = client_for(owner)
    mission_id = uuid.uuid4()
    t = now_ms() - 10_000
    ok(upload(client, [op("PUT", "missions", mission_id, mission_data("Alpha", t))]))
    [created] = new_events()
    assert (created.subject, created.action, created.subject_id) == (
        "mission",
        "created",
        str(mission_id),
    )
    assert created.fields == ["name"]
    assert created.values == {"name": "Alpha"}
    assert created.subject_name == "Alpha"
    assert created.occurred_at == t

    mark = last_id()
    ok(
        upload(
            client, [op("PATCH", "missions", mission_id, {"name": "Bravo", "updated_at": t + 1})]
        )
    )
    [renamed] = new_events(mark)
    assert (renamed.action, renamed.fields, renamed.values) == (
        "updated",
        ["name"],
        {"name": "Bravo"},
    )
    assert renamed.subject_name == "Alpha"  # the name before the rename

    from missions.models import Mission

    mission = Mission.objects.get(pk=mission_id)
    mark = last_id()
    overlay_id = make_overlay(client, mission)
    [o_created] = new_events(mark)
    assert (o_created.subject, o_created.action) == ("overlay", "created")
    assert o_created.fields == ["name", "sort_order"]
    assert o_created.values == {"name": "Phase 1", "sort_order": 0}

    mark = last_id()
    ok(upload(client, [op("PATCH", "overlays", overlay_id, {"name": "Phase 2"})]))
    [o_renamed] = new_events(mark)
    assert (o_renamed.action, o_renamed.values, o_renamed.subject_name) == (
        "updated",
        {"name": "Phase 2"},
        "Phase 1",  # the name before the rename
    )

    mark = last_id()
    ok(upload(client, [op("DELETE", "overlays", overlay_id)]))
    [o_deleted] = new_events(mark)
    assert (o_deleted.action, o_deleted.subject_name) == ("deleted", "Phase 2")


def test_events_endpoint():
    owner, member, outsider = make_user("o@x.com"), make_user("m@x.com"), make_user("x@x.com")
    mission = make_mission(owner, members=[member])
    oc, mc = client_for(owner), client_for(member)
    base = now_ms() - 100_000
    item_ids = [make_item(oc, mission, t=base + i) for i in range(3)]
    member_item = make_item(mc, mission, t=base + 10)

    res = mc.get(events_url(mission))
    assert res.status_code == 200
    body = res.json()
    results = body["results"]
    assert [r["subject_id"] for r in results] == [
        str(i) for i in [member_item, *reversed(item_ids)]
    ]
    first = results[0]
    assert "mission" not in first
    assert set(first) >= {
        "id",
        "actor_public_id",
        "occurred_at",
        "received_at",
        "subject",
        "subject_id",
        "action",
        "fields",
        "values",
        "target_public_id",
        "subject_name",
        "item_kind",
        "sidc",
    }

    res = mc.get(events_url(mission), {"since": base + 2})
    assert [r["subject_id"] for r in res.json()["results"]] == [str(member_item), str(item_ids[2])]
    res = mc.get(events_url(mission), {"subject_id": str(item_ids[1])})
    assert [r["subject_id"] for r in res.json()["results"]] == [str(item_ids[1])]
    res = mc.get(events_url(mission), {"actor": member.public_id})
    assert [r["subject_id"] for r in res.json()["results"]] == [str(member_item)]
    assert mc.get(events_url(mission), {"since": "soon"}).status_code == 400

    # Cursor paging walks every event once, newest first.
    seen, url = [], events_url(mission) + "?page_size=2"
    pages = 0
    while url:
        page = mc.get(url).json()
        seen += [r["id"] for r in page["results"]]
        url, pages = page["next"], pages + 1
    assert seen == sorted(
        MissionEvent.objects.filter(mission=mission).values_list("id", flat=True), reverse=True
    )
    assert pages > 1

    assert client_for(outsider).get(events_url(mission)).status_code == 404
    missing = type("M", (), {"id": uuid.uuid4()})
    assert mc.get(events_url(missing)).status_code == 404
    ok(upload(oc, [op("DELETE", "missions", mission.id)]))  # soft deleted: member departs
    assert MissionEvent.objects.filter(mission=mission).exists()
    assert mc.get(events_url(mission)).status_code == 404
    assert oc.get(events_url(mission)).status_code == 404


def test_ids_increase():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    first, second, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ok(
        upload(
            client,
            [
                op("PUT", "map_items", first, item_data(mission)),
                op("PUT", "map_items", second, item_data(mission)),
            ],
        )
    )
    ok(upload(client, [op("PUT", "map_items", third, item_data(mission))]))
    events = new_events()
    assert [e.subject_id for e in events] == [str(first), str(second), str(third)]
    assert [e.id for e in events] == sorted(e.id for e in events)


def test_cascaded_link_removal_is_logged():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    item_id = make_item(client, mission)
    first, second = make_overlay(client, mission), make_overlay(client, mission, "Phase 2")
    links = [uuid.uuid4(), uuid.uuid4()]
    for link_id, overlay_id in zip(links, (first, second), strict=True):
        data = link_data(mission, item_id, overlay_id)
        ok(upload(client, [op("PUT", "map_item_overlays", link_id, data)]))

    # The batch deletes one link itself, then the item: the other link goes by cascade.
    mark = last_id()
    ok(
        upload(
            client,
            [op("DELETE", "map_item_overlays", links[0]), op("DELETE", "map_items", item_id)],
        )
    )
    got = [(e.subject, e.action, e.subject_id, e.subject_name) for e in new_events(mark)]
    assert got == [
        ("map_item_overlay", "deleted", str(links[0]), "Bridge → Phase 1"),  # by the batch
        ("map_item_overlay", "deleted", str(links[1]), "Bridge → Phase 2"),  # by cascade
        ("map_item", "deleted", str(item_id), "Bridge"),
    ]

    # Deleting an overlay logs its links too.
    item_id = make_item(client, mission)
    link_id = uuid.uuid4()
    ok(
        upload(
            client, [op("PUT", "map_item_overlays", link_id, link_data(mission, item_id, first))]
        )
    )
    mark = last_id()
    ok(upload(client, [op("DELETE", "overlays", first)]))
    got = [(e.subject, e.subject_id, e.subject_name) for e in new_events(mark)]
    assert got == [
        ("map_item_overlay", str(link_id), "Bridge → Phase 1"),
        ("overlay", str(first), "Phase 1"),
    ]


def test_events_after_id():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    make_item(client, mission)
    seen = MissionEvent.objects.filter(mission=mission).order_by("-id").first().id
    # An offline edit arrives later with an older time: still "after" the last-seen id.
    late = make_item(client, mission, t=now_ms() - 10_000_000)
    res = client.get(events_url(mission), {"after_id": seen})
    assert res.status_code == 200
    assert [r["subject_id"] for r in res.json()["results"]] == [str(late)]
    assert client.get(events_url(mission), {"after_id": "x"}).status_code == 400

    from drf_spectacular.generators import SchemaGenerator

    paths = SchemaGenerator().get_schema(request=None, public=True)["paths"]
    params = {
        p["name"]: p for p in paths["/api/v1/missions/{mission_id}/events/"]["get"]["parameters"]
    }
    assert params["after_id"]["schema"]["type"] == "integer"


def test_event_stores_the_actor_callsign_at_the_time():
    owner = make_user("o@x.com")
    owner.preferred_callsign = "VIPER 1"
    owner.save()
    mission = make_mission(owner)
    client = client_for(owner)
    make_item(client, mission)
    owner.preferred_callsign = "VIPER 2"
    owner.save()

    assert MissionEvent.objects.get(subject="map_item").actor_callsign == "VIPER 1"
    [renamed, event] = ok_events(client, mission)
    assert (event["subject"], event["actor_callsign"]) == ("map_item", "VIPER 1")
    # The rename is logged by the callsign shown in the mission after it.
    assert (renamed["action"], renamed["actor_callsign"]) == ("callsign_changed", "VIPER 2")


def ok_events(client, mission):
    res = client.get(events_url(mission))
    assert res.status_code == 200, res.json()
    return res.json()["results"]


def test_event_by_public_id_string_looks_up_the_callsign():
    from missions import events

    owner = make_user("o@x.com")
    owner.preferred_callsign = "VIPER 1"
    owner.save()
    mission = make_mission(owner)
    for actor in (owner.public_id, "ZZZZZZZZZ"):
        events.record(
            mission,
            actor,
            subject="mission",
            subject_id=mission.id,
            action="updated",
            occurred_at=now_ms(),
        )
    stored = list(MissionEvent.objects.order_by("id").values_list("actor_callsign", flat=True))
    assert stored == ["VIPER 1", ""]


def add_event_at(mission, received_at):
    event = MissionEvent.objects.create(
        mission=mission,
        actor_public_id="AAAAAAAAA",
        occurred_at=now_ms(),
        subject="mission",
        subject_id=str(mission.id),
        action="updated",
    )
    MissionEvent.objects.filter(pk=event.pk).update(received_at=received_at)
    return event.pk


def test_lapsed_member_sees_events_received_before_their_last_subscription_ended():
    from datetime import timedelta

    from django.utils import timezone

    from subscriptions.models import Subscription

    owner = make_user("o@x.com")
    member = make_user("m@x.com", subscribed=False)
    mission = make_mission(owner, members=[member])
    now = timezone.now()

    def sub(start_days, end_days):
        Subscription.objects.create(
            user=member,
            starts_at=now - timedelta(days=start_days),
            expires_at=now - timedelta(days=end_days),
        )

    sub(100, 90)  # A
    first = add_event_at(mission, now - timedelta(days=95))
    between = add_event_at(mission, now - timedelta(days=80))
    sub(70, 60)  # B
    during = add_event_at(mission, now - timedelta(days=65))
    add_event_at(mission, now - timedelta(days=10))

    res = client_for(member).get(events_url(mission))
    assert res.status_code == 200, res.json()
    assert {e["id"] for e in res.json()["results"]} == {first, between, during}


def test_never_subscribed_member_sees_no_events():
    from django.utils import timezone

    owner = make_user("o@x.com")
    member = make_user("m@x.com", subscribed=False)
    mission = make_mission(owner, members=[member])
    add_event_at(mission, timezone.now())
    res = client_for(member).get(events_url(mission))
    assert res.status_code == 200
    assert res.json()["results"] == []


def test_subscribed_member_sees_every_event():
    from datetime import timedelta

    from django.utils import timezone

    owner = make_user("o@x.com")
    member = make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    old = add_event_at(mission, timezone.now() - timedelta(days=400))
    new = add_event_at(mission, timezone.now())
    res = client_for(member).get(events_url(mission))
    assert {e["id"] for e in res.json()["results"]} == {old, new}


def test_prune_deletes_events_received_before_the_cutoff():
    from datetime import timedelta

    from django.utils import timezone

    from missions import events

    mission = make_mission(make_user("o@x.com"))
    old = add_event_at(mission, timezone.now() - timedelta(days=31))
    new = add_event_at(mission, timezone.now() - timedelta(days=29))
    assert events.prune(30) == 1
    assert set(MissionEvent.objects.filter(pk__in=[old, new]).values_list("pk", flat=True)) == {new}


def test_prune_events_command_uses_the_site_setting():
    from datetime import timedelta
    from io import StringIO

    from django.core.management import call_command
    from django.utils import timezone

    from core.models import SiteSettings

    SiteSettings(event_retention_days=10).save()
    mission = make_mission(make_user("o@x.com"))
    old = add_event_at(mission, timezone.now() - timedelta(days=11))
    new = add_event_at(mission, timezone.now() - timedelta(days=9))
    out = StringIO()
    call_command("prune_events", stdout=out)
    assert set(MissionEvent.objects.filter(pk__in=[old, new]).values_list("pk", flat=True)) == {new}
    assert "Pruned 1 events." in out.getvalue()


def test_created_events_are_dated_when_the_row_was_created():
    """A first copy uploads a row edited after it was made (e.g. renamed) as one PUT: its
    "added" event is dated when it was made, not at its last edit."""
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    made, edited = now_ms() - 50_000, now_ms() - 10_000
    item_id, overlay_id, mission_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ok(
        upload(
            client,
            [
                op("PUT", "missions", mission_id, {**mission_data(t=edited), "created_at": made}),
                op(
                    "PUT",
                    "map_items",
                    item_id,
                    {**item_data(mission, t=edited), "created_at": made},
                ),
                op(
                    "PUT",
                    "overlays",
                    overlay_id,
                    {**overlay_data(mission, t=edited), "created_at": made},
                ),
            ],
        )
    )
    times = {e.subject: e.occurred_at for e in new_events() if e.action == "created"}
    assert times == {"mission": made, "map_item": made, "overlay": made}


def test_created_event_time_is_held_to_the_server_clock():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    future = now_ms() + 3_600_000
    before = now_ms()
    ok(upload(client, [op("PUT", "overlays", uuid.uuid4(), {**overlay_data(mission, t=future)})]))
    [created] = new_events()
    assert before <= created.occurred_at <= now_ms()


def test_an_edit_is_still_dated_at_its_edit_time():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    client = client_for(owner)
    made = now_ms() - 50_000
    overlay_id = uuid.uuid4()
    ok(upload(client, [op("PUT", "overlays", overlay_id, overlay_data(mission, t=made))]))
    after = last_id()
    edited = now_ms() - 10_000
    patch = {"name": "Phase 2", "updated_at": edited}
    ok(upload(client, [op("PATCH", "overlays", overlay_id, patch)]))
    [updated] = new_events(after)
    assert (updated.action, updated.occurred_at) == ("updated", edited)


def test_an_update_names_the_row_as_it_was_before_the_change():
    """A rename's event keeps both names: `subject_name` from before, `values` the new one."""
    owner = make_user("o@x.com")
    mission = make_mission(owner, name="Op 1")
    client = client_for(owner)
    item_id = make_item(client, mission)  # "Bridge"
    overlay_id = make_overlay(client, mission)  # "Phase 1"
    after = last_id()
    t = now_ms()
    ok(
        upload(
            client,
            [
                op("PATCH", "missions", mission.id, {"name": "Op Iron", "updated_at": t}),
                op("PATCH", "map_items", item_id, {"name": "Ford", "updated_at": t}),
                op("PATCH", "overlays", overlay_id, {"name": "Phase 2", "updated_at": t}),
                op("PATCH", "map_items", item_id, {"notes": "deep", "updated_at": t + 1}),
            ],
        )
    )
    got = [(e.subject, e.subject_name, e.values) for e in new_events(after)]
    assert got == [
        ("mission", "Op 1", {"name": "Op Iron"}),
        ("map_item", "Bridge", {"name": "Ford"}),
        ("overlay", "Phase 1", {"name": "Phase 2"}),
        ("map_item", "Ford", {"notes": "deep"}),
    ]


def test_a_callsign_change_is_logged_where_the_shown_callsign_changes_with_the_old_and_new():
    # Every event keeps the callsign of its time: this one links the old callsign's rows to the
    # new one's. A mission where they set their own callsign shows no change, so logs nothing.
    owner, member = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    first, second = make_mission(owner, members=[member]), make_mission(owner, members=[member])
    own = make_mission(owner, members=[member])
    row = MissionMember.objects.get(mission=own, user=member)
    row.mission_callsign = "GHOST"
    row.save()
    mark = last_id()
    member.preferred_callsign = "VIPER"
    member.save()
    changed = new_events(mark)
    assert {e.mission_id for e in changed} == {first.id, second.id}
    for e in changed:
        assert (e.subject, e.action, e.subject_id, e.target_public_id) == (
            "member",
            "callsign_changed",
            member.public_id,
            member.public_id,
        )
        assert (e.actor_public_id, e.actor_callsign) == (member.public_id, "VIPER")
        assert e.subject_name == "HAWK"
        assert (e.fields, e.values) == (["callsign"], {"callsign": "VIPER"})


def test_no_callsign_event_without_a_new_shown_callsign_or_outside_active_missions():
    owner, member = make_user("o@x.com"), make_user("m@x.com", callsign="HAWK")
    mission = make_mission(owner, members=[member])
    mark = last_id()
    member.first_name = "Jo"
    member.rank = "SGT"
    member.save()
    member.save()
    assert new_events(mark) == []
    MissionMember.objects.filter(mission=mission, user=member).update(
        state=MissionMember.State.DEPARTING
    )
    member.preferred_callsign = "VIPER"
    member.save()
    assert new_events(mark) == []
    # The departing row still shows the account's, ready for a rejoin.
    assert MissionMember.objects.get(mission=mission, user=member).callsign == "VIPER"
    # Taken by another active member: the mission keeps the old one (note kept), and logs nothing.
    MissionMember.objects.filter(mission=mission, user=member).update(
        state=MissionMember.State.ACTIVE
    )
    owner.preferred_callsign = "KITE"
    owner.save()
    mark = last_id()
    member.preferred_callsign = "KITE"
    member.save()
    assert new_events(mark) == []
    row = MissionMember.objects.get(mission=mission, user=member)
    assert (row.callsign, row.callsign_note) == ("VIPER", "kept")
