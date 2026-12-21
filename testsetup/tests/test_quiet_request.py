"""A join request that tells nobody: the inbox stamp stays put, so only pulling down on Team
(Android) shows it. For the Maestro flow on pull to refresh."""

import uuid

import pytest
from django.test import override_settings
from django.urls import reverse

from missions.models import Inbox, MissionJoinRequest
from missions.tests.conftest import client_for, make_mission, make_user

ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t2@x.dev"}))


def ask(user, mission_id):
    return client_for(user).post(
        reverse("test-setup-quiet-request"), {"mission_id": str(mission_id)}, format="json"
    )


@pytest.mark.django_db
@ON
def test_asks_to_join_without_moving_anyones_inbox_stamp():
    host = make_user("t1@x.dev")
    mission = make_mission(host)
    asker = make_user("t2@x.dev")
    before = dict(Inbox.objects.values_list("user_id", "changed_at"))
    res = ask(asker, mission.pk)
    assert res.status_code == 201
    made = MissionJoinRequest.objects.get(mission=mission, user=asker)
    assert made.state == MissionJoinRequest.State.PENDING
    assert res.json() == {"id": str(made.pk)}
    assert dict(Inbox.objects.values_list("user_id", "changed_at")) == before
    # The host's list (what a pull fetches) has it.
    listed = client_for(host).get(reverse("mission-join-requests", args=[mission.pk])).json()
    assert [r["id"] for r in listed] == [str(made.pk)]


@pytest.mark.django_db
@ON
def test_an_unknown_mission_is_404():
    asker = make_user("t2@x.dev")
    assert ask(asker, uuid.uuid4()).status_code == 404


@pytest.mark.django_db
@ON
def test_needs_a_mission_id():
    asker = make_user("t2@x.dev")
    res = client_for(asker).post(reverse("test-setup-quiet-request"), {}, format="json")
    assert res.status_code == 400


@pytest.mark.django_db
@ON
def test_a_member_is_refused():
    host = make_user("t1@x.dev")
    asker = make_user("t2@x.dev")
    mission = make_mission(host, members=[asker])
    assert ask(asker, mission.pk).status_code == 409
