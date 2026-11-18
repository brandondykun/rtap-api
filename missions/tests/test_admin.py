import json
import uuid
from datetime import timedelta

import pytest
from django.contrib import admin as django_admin
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from conftest import PASSWORD
from missions.lifecycle import remove_member
from missions.models import (
    MapItem,
    Mission,
    MissionEvent,
    MissionInvite,
    MissionMember,
    RefusedUpload,
    SetAsideOperation,
)

from .conftest import make_mission, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin_client():
    staff = User.objects.create_superuser("admin@example.com", PASSWORD)
    client = Client()
    client.force_login(staff)
    return client


def add_item(mission, by, name="Bridge"):
    return MapItem.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        kind="point",
        geometry="{}",
        name=name,
        created_by=by.public_id,
        updated_by=by.public_id,
        created_at=1,
        updated_at=1,
    )


def add_refused(user, **extra):
    fields = {"body": '{"operations": [1]}', "code": "forbidden_operation", "detail": "no"}
    return RefusedUpload.objects.create(user=user, **{**fields, **extra})


def add_set_aside(user, mission_id=None, **extra):
    fields = {
        "batch_id": uuid.uuid4(),
        "mission_id": mission_id,
        "operation": {"op": "PUT", "type": "map_items", "id": "x"},
        "reason": "mission_departing",
    }
    return SetAsideOperation.objects.create(user=user, **{**fields, **extra})


def depart(mission, user):
    remove_member(mission, MissionMember.objects.get(mission=mission, user=user), force=False)


def changelist(client, model, **params):
    return client.get(reverse(f"admin:missions_{model}_changelist"), params)


def rows(response):
    return list(response.context["cl"].result_list)


def test_mission_changelist(admin_client):
    owner, other = make_user("o@x.com"), make_user("p@x.com")
    live = make_mission(owner, members=[other], name="Live Op")
    gone = make_mission(other, name="Gone Op")
    Mission.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
    add_item(live, owner)

    response = changelist(admin_client, "mission")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Live Op" in body and "o@x.com" in body
    assert {m.name for m in rows(response)} == {"Live Op", "Gone Op"}

    by_owner = changelist(admin_client, "mission", q=owner.public_id.replace("-", "").lower())
    assert [m.name for m in rows(by_owner)] == ["Live Op"]
    by_dash = changelist(admin_client, "mission", q=other.public_id)
    assert [m.name for m in rows(by_dash)] == ["Gone Op"]

    deleted = changelist(admin_client, "mission", state="deleted")
    assert [m.name for m in rows(deleted)] == ["Gone Op"]
    active = changelist(admin_client, "mission", state="active")
    assert [m.name for m in rows(active)] == ["Live Op"]

    model_admin = django_admin.site._registry[Mission]
    assert model_admin.member_count(live) == 2
    assert model_admin.item_count(live) == 1


def test_mission_change_page(admin_client):
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member], name="Live Op")
    MissionInvite.objects.create(
        mission=mission, invited_user=make_user("i@x.com"), invited_by=owner
    )
    leaver = make_user("l@x.com")
    MissionMember.objects.create(mission=mission, user=leaver)
    depart(mission, leaver)
    add_item(mission, owner, name="Bridge Seven")
    for n in range(60):
        MissionEvent.objects.create(
            mission=mission,
            actor_public_id=owner.public_id,
            occurred_at=n,
            subject="map_item",
            subject_id=str(n),
            action="created",
            subject_name=f"Event {n}",
        )

    response = admin_client.get(reverse("admin:missions_mission_change", args=[mission.pk]))
    assert response.status_code == 200
    body = response.content.decode()
    assert "m@x.com" in body and "i@x.com" in body and "Bridge Seven" in body
    assert "Waiting departures" in body and "l@x.com" in body
    assert "Event 59" in body and "Event 10" in body and "Event 9<" not in body
    assert "Event 0<" not in body
    assert body.index("Event 59") < body.index("Event 58")  # newest first
    assert "_save" not in body  # nothing to save

    model_admin = django_admin.site._registry[Mission]
    request = response.wsgi_request
    for inline in model_admin.get_inline_instances(request, mission):
        assert not inline.has_add_permission(request, mission)
        assert not inline.has_change_permission(request, mission)
        assert not inline.has_delete_permission(request, mission)


def test_nothing_in_missions_can_be_added_changed_or_deleted(admin_client):
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    item = add_item(mission, owner)
    request = admin_client.get(reverse("admin:index")).wsgi_request
    for model_admin in django_admin.site._registry.values():
        if model_admin.model._meta.app_label != "missions":
            continue
        assert not model_admin.has_delete_permission(request), model_admin
        assert not model_admin.has_add_permission(request), model_admin
        assert not model_admin.has_change_permission(request), model_admin
    response = admin_client.get(reverse("admin:missions_mapitem_change", args=[item.pk]))
    assert response.status_code == 200
    assert admin_client.post(
        reverse("admin:missions_mapitem_delete", args=[item.pk]), {"post": "yes"}
    ).status_code in (302, 403)
    assert MapItem.objects.filter(pk=item.pk).exists()


def test_refused_and_set_aside_admin(admin_client):
    user = make_user("u@x.com")
    refused = add_refused(user, body=json.dumps({"operations": [{"op": "PUT"}]}))
    other = add_refused(user, body="not json {", code="invalid_operation")
    set_aside = add_set_aside(user)

    assert refused in rows(changelist(admin_client, "refusedupload"))
    detail = admin_client.get(reverse("admin:missions_refusedupload_change", args=[refused.pk]))
    assert detail.status_code == 200
    assert "&quot;operations&quot;" in detail.content.decode()
    raw = admin_client.get(reverse("admin:missions_refusedupload_change", args=[other.pk]))
    assert "not json {" in raw.content.decode()

    detail = admin_client.get(
        reverse("admin:missions_setasideoperation_change", args=[set_aside.pk])
    )
    assert detail.status_code == 200
    assert "map_items" in detail.content.decode()

    response = admin_client.post(
        reverse("admin:missions_refusedupload_changelist"),
        {"action": "mark_resolved", "_selected_action": [str(refused.pk)]},
    )
    assert response.status_code == 302
    refused.refresh_from_db()
    other.refresh_from_db()
    assert refused.resolved_at is not None and other.resolved_at is None
    unresolved = changelist(admin_client, "refusedupload", resolved="no")
    assert rows(unresolved) == [other]

    admin_client.post(
        reverse("admin:missions_refusedupload_changelist"),
        {"action": "mark_unresolved", "_selected_action": [str(refused.pk)]},
    )
    refused.refresh_from_db()
    assert refused.resolved_at is None

    admin_client.post(
        reverse("admin:missions_setasideoperation_changelist"),
        {"action": "mark_resolved", "_selected_action": [str(set_aside.pk)]},
    )
    set_aside.refresh_from_db()
    assert set_aside.resolved_at is not None
    assert rows(changelist(admin_client, "setasideoperation", resolved="no")) == []

    # Stored data is never edited from the admin.
    post = admin_client.post(
        reverse("admin:missions_refusedupload_change", args=[refused.pk]), {"body": "changed"}
    )
    assert post.status_code in (302, 403)
    refused.refresh_from_db()
    assert refused.body != "changed"


def staff_client(*codenames):
    from django.contrib.auth.models import Permission

    staff = User.objects.create_user("staff@example.com", PASSWORD, is_staff=True)
    staff.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    client = Client()
    client.force_login(staff)
    return client


def test_view_only_staff_cannot_resolve():
    client = staff_client("view_refusedupload", "view_setasideoperation")
    user = make_user("u@x.com")
    stored = {"refusedupload": add_refused(user), "setasideoperation": add_set_aside(user)}
    for model, obj in stored.items():
        url = reverse(f"admin:missions_{model}_changelist")
        page = client.get(url)
        assert page.status_code == 200
        form = page.context["action_form"]  # None when no action is offered at all
        assert form is None or "mark_resolved" not in dict(form.fields["action"].choices)
        client.post(url, {"action": "mark_resolved", "_selected_action": [str(obj.pk)]})
        obj.refresh_from_db()
        assert obj.resolved_at is None


def test_staff_with_change_permission_can_resolve():
    client = staff_client(
        "view_refusedupload",
        "change_refusedupload",
        "view_setasideoperation",
        "change_setasideoperation",
    )
    user = make_user("u@x.com")
    stored = {"refusedupload": add_refused(user), "setasideoperation": add_set_aside(user)}
    for model, obj in stored.items():
        url = reverse(f"admin:missions_{model}_changelist")
        page = client.get(url)
        assert "mark_resolved" in dict(page.context["action_form"].fields["action"].choices)
        client.post(url, {"action": "mark_resolved", "_selected_action": [str(obj.pk)]})
        obj.refresh_from_db()
        assert obj.resolved_at is not None


def test_dashboard_counts(admin_client):
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    live = make_mission(owner, members=[a, b])
    gone = make_mission(owner)
    Mission.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
    MissionInvite.objects.create(mission=live, invited_user=make_user("i@x.com"), invited_by=owner)
    depart(live, a)
    old = timezone.now() - timedelta(days=3)
    MissionMember.objects.filter(user=a).update(departed_at=old)
    depart(live, b)
    add_refused(owner)
    add_refused(owner, resolved_at=timezone.now())
    add_set_aside(owner)
    add_set_aside(owner, resolved_at=timezone.now())
    add_set_aside(owner)

    response = admin_client.get(reverse("admin:index"))
    assert response.status_code == 200
    cards = {c["title"]: c for c in response.context["mission_cards"]}
    assert cards["Missions"]["value"] == 1
    assert cards["Pending invites"]["value"] == 1
    assert cards["Waiting departures"]["value"] == 2
    assert cards["Unresolved refused uploads"]["value"] == 1
    assert cards["Unresolved set-aside operations"]["value"] == 2
    assert response.context["oldest_departure"] == old
    for title, model, query in (
        ("Missions", "mission", "state=active"),
        ("Pending invites", "missioninvite", ""),
        ("Waiting departures", "missionmember", "state=departing"),
        ("Unresolved refused uploads", "refusedupload", "resolved=no"),
        ("Unresolved set-aside operations", "setasideoperation", "resolved=no"),
    ):
        href = cards[title]["href"]
        assert href.startswith(reverse(f"admin:missions_{model}_changelist"))
        assert href.endswith(query)
        assert admin_client.get(href).status_code == 200
    assert "Oldest waiting departure" in response.content.decode()


def test_user_delete_page_still_works_for_a_member(admin_client):
    owner = make_user("o@x.com")
    make_mission(owner)
    response = admin_client.get(reverse("admin:accounts_user_delete", args=[owner.pk]))
    assert response.status_code == 200
    assert "cannot delete" not in response.content.decode().lower()


def owner_with_shared_mission():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member], name="Shared Op")
    item = add_item(mission, owner)
    return owner, member, mission, item


def assert_owner_gone_mission_kept(owner, member, mission, item):
    assert not User.objects.filter(pk=owner.pk).exists()
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert MapItem.objects.filter(pk=item.pk).exists()
    row = MissionMember.objects.get(mission=mission, user=member)
    assert row.state == MissionMember.State.DEPARTING
    assert MissionEvent.objects.filter(
        mission=mission, subject="mission", action="deleted"
    ).exists()


def test_user_delete_post_ends_their_mission_without_losing_it(admin_client):
    owner, member, mission, item = owner_with_shared_mission()
    response = admin_client.post(
        reverse("admin:accounts_user_delete", args=[owner.pk]), {"post": "yes"}
    )
    assert response.status_code == 302
    assert_owner_gone_mission_kept(owner, member, mission, item)


def test_user_changelist_delete_selected_ends_their_mission_without_losing_it(admin_client):
    owner, member, mission, item = owner_with_shared_mission()
    response = admin_client.post(
        reverse("admin:accounts_user_changelist"),
        {"action": "delete_selected", "_selected_action": [str(owner.pk)], "post": "yes"},
    )
    assert response.status_code == 302
    assert_owner_gone_mission_kept(owner, member, mission, item)


def test_mission_delete_stays_forbidden(admin_client):
    owner, member, mission, item = owner_with_shared_mission()
    url = reverse("admin:missions_mission_delete", args=[mission.pk])
    assert admin_client.get(url).status_code == 403
    assert admin_client.post(url, {"post": "yes"}).status_code == 403
    response = admin_client.post(
        reverse("admin:missions_mission_changelist"),
        {"action": "delete_selected", "_selected_action": [str(mission.pk)], "post": "yes"},
    )
    assert response.status_code in (200, 302, 403)
    assert Mission.objects.filter(pk=mission.pk, deleted_at__isnull=True).exists()
    assert MapItem.objects.filter(pk=item.pk).exists()
    assert MissionMember.objects.filter(mission=mission).count() == 2


def test_deleted_rows_and_aliases_changelists_load(admin_client):
    for model in ("deletedrow", "mapitemoverlayalias"):
        assert changelist(admin_client, model).status_code == 200
        assert admin_client.get(reverse(f"admin:missions_{model}_add")).status_code == 403
