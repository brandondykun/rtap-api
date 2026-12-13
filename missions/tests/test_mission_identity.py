import pytest

from missions.models import MissionEvent, MissionMember
from missions.tests.conftest import client_for, make_mission, make_user

pytestmark = pytest.mark.django_db


def setup():
    owner = make_user("o@x.com", callsign="RAVEN")
    member = make_user("m@x.com", callsign="HAWK")
    mission = make_mission(owner, members=[member])
    return owner, member, mission, f"/api/v1/missions/{mission.id}/me/"


def test_a_member_sets_and_clears_their_mission_callsign_and_rank():
    _, member, _, url = setup()
    mc = client_for(member)
    res = mc.patch(url, {"callsign": " ghost ", "rank": "lt"}, format="json")
    assert res.status_code == 200
    assert res.json() == {
        "callsign": "GHOST",
        "rank": "lt",
        "mission_callsign": "GHOST",
        "mission_rank": "lt",
        "callsign_note": "",
        "mission_role": "",
        "mission_leader": False,
    }
    assert mc.patch(url, {"callsign": "", "rank": ""}, format="json").json()["callsign"] == "HAWK"


def test_either_field_may_be_omitted():
    _, member, _, url = setup()
    mc = client_for(member)
    mc.patch(url, {"callsign": "GHOST", "rank": "LT"}, format="json")
    body = mc.patch(url, {"rank": "CPT"}, format="json").json()
    assert (body["mission_callsign"], body["mission_rank"]) == ("GHOST", "CPT")


def test_a_taken_callsign_is_refused():
    _, member, _, url = setup()
    res = client_for(member).patch(url, {"callsign": "RAVEN"}, format="json")
    assert res.status_code == 409
    assert res.json()["code"] == "callsign_taken"


def test_bad_values_are_field_errors():
    _, member, _, url = setup()
    mc = client_for(member)
    res = mc.patch(url, {"callsign": "BAD!!<>"}, format="json")
    assert res.status_code == 400
    body = res.json()
    assert body["code"] == "invalid"
    assert body["fields"]["callsign"]
    assert mc.patch(url, {"rank": "x" * 25}, format="json").status_code == 400


def test_the_account_s_own_value_is_stored_as_following_the_account():
    _, member, _, url = setup()
    member.rank = "SGT"
    member.save()
    res = client_for(member).patch(url, {"callsign": "HAWK", "rank": "SGT"}, format="json")
    assert res.json()["mission_callsign"] == ""
    assert res.json()["mission_rank"] == ""


def test_setting_a_callsign_clears_a_note_and_logs_the_change():
    _, member, mission, url = setup()
    MissionMember.objects.filter(user=member).update(callsign_note="numbered")
    res = client_for(member).patch(url, {"callsign": "GHOST"}, format="json")
    assert res.json()["callsign_note"] == ""
    event = MissionEvent.objects.filter(mission=mission, action="callsign_changed").latest("id")
    assert event.values == {"callsign": "GHOST"}


def test_a_rank_only_change_logs_nothing():
    _, member, mission, url = setup()
    client_for(member).patch(url, {"rank": "LT"}, format="json")
    assert not MissionEvent.objects.filter(mission=mission, action="callsign_changed").exists()


def test_only_active_members_can_set_theirs():
    owner, member, mission, url = setup()
    outsider = make_user("x@x.com")
    assert client_for(outsider).patch(url, {"callsign": "A"}, format="json").status_code == 404
    MissionMember.objects.filter(user=member).update(state=MissionMember.State.DEPARTING)
    assert client_for(member).patch(url, {"callsign": "A"}, format="json").status_code == 404
    assert client_for(owner).patch(url, {"callsign": "BOSS"}, format="json").status_code == 200


def test_a_lapsed_subscriber_can_still_set_theirs():
    from subscriptions.models import Subscription

    _, member, _, url = setup()
    assert Subscription.objects.filter(user=member).exists()
    Subscription.objects.filter(user=member).delete()
    assert not Subscription.objects.filter(user=member).exists()
    assert client_for(member).patch(url, {"callsign": "GHOST"}, format="json").status_code == 200


def test_clearing_into_an_account_callsign_another_member_now_shows_is_refused():
    owner, member, mission, url = setup()
    mc = client_for(member)
    assert mc.patch(url, {"callsign": "GHOST"}, format="json").status_code == 200
    MissionMember.objects.filter(user=owner).update(mission_callsign="HAWK")
    MissionMember.objects.get(user=owner).save()
    res = mc.patch(url, {"callsign": ""}, format="json")
    assert res.status_code == 409
    assert res.json()["code"] == "callsign_taken"


def test_a_member_sets_role_and_leader():
    _, member, mission, url = setup()
    res = client_for(member).patch(url, {"role": "110102", "leader": True}, format="json")
    assert res.status_code == 200
    assert (res.json()["mission_role"], res.json()["mission_leader"]) == ("110102", True)
    row = MissionMember.objects.get(mission=mission, user=member)
    assert (row.mission_role, row.mission_leader) == ("110102", True)


def test_role_and_leader_default_to_unspecified():
    _, member, mission, _ = setup()
    row = MissionMember.objects.get(mission=mission, user=member)
    assert (row.mission_role, row.mission_leader) == ("", False)


def test_a_callsign_only_change_keeps_the_role():
    _, member, _, url = setup()
    mc = client_for(member)
    mc.patch(url, {"role": "110301", "leader": True}, format="json")
    body = mc.patch(url, {"callsign": "GHOST"}, format="json").json()
    assert (body["mission_role"], body["mission_leader"]) == ("110301", True)


def test_a_role_only_change_logs_nothing():
    _, member, mission, url = setup()
    client_for(member).patch(url, {"role": "110102", "leader": True}, format="json")
    assert not MissionEvent.objects.filter(mission=mission, action="callsign_changed").exists()


@pytest.mark.parametrize("role", ["1101", "130101", "11010a", "1101011", "abc"])
def test_bad_roles_are_field_errors(role):
    _, member, _, url = setup()
    res = client_for(member).patch(url, {"role": role}, format="json")
    assert res.status_code == 400
    assert res.json()["fields"]["role"]


def test_an_empty_role_is_unspecified():
    _, member, _, url = setup()
    mc = client_for(member)
    mc.patch(url, {"role": "110102"}, format="json")
    res = mc.patch(url, {"role": ""}, format="json")
    assert res.status_code == 200
    assert res.json()["mission_role"] == ""
