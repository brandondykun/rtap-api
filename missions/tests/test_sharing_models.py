import pytest

from missions.access import seats_used
from missions.models import MissionJoinRequest, MissionMember

from .conftest import make_mission, make_user

pytestmark = pytest.mark.django_db


def test_new_missions_get_distinct_join_codes():
    owner = make_user("a@example.com")
    one, two = make_mission(owner), make_mission(owner)
    assert one.join_code != two.join_code
    assert len(one.join_code) >= 22


def test_member_row_carries_public_id_callsign_and_owner_flag():
    owner = make_user("a@example.com")
    owner.preferred_callsign = "BOSS"
    owner.save()
    other = make_user("b@example.com", callsign="")
    mission = make_mission(owner, members=[other])
    mine = MissionMember.objects.get(mission=mission, user=owner)
    theirs = MissionMember.objects.get(mission=mission, user=other)
    assert (mine.public_id, mine.callsign, mine.is_owner) == (owner.public_id, "BOSS", True)
    assert (theirs.public_id, theirs.callsign, theirs.is_owner) == (other.public_id, "", False)


def test_callsign_change_updates_member_rows():
    owner = make_user("a@example.com")
    other = make_user("b@example.com")
    make_mission(owner, members=[other], name="One")
    make_mission(owner, members=[other], name="Two")
    other.preferred_callsign = "NEWCALL"
    other.save()
    rows = MissionMember.objects.filter(user=other)
    assert rows.count() == 2
    assert {row.callsign for row in rows} == {"NEWCALL"}


def test_seats_count_pending_requests_not_declined():
    owner = make_user("a@example.com")
    mission = make_mission(owner)
    assert seats_used(mission) == 1
    MissionJoinRequest.objects.create(mission=mission, user=make_user("b@example.com"))
    MissionJoinRequest.objects.create(
        mission=mission,
        user=make_user("c@example.com"),
        state=MissionJoinRequest.State.DECLINED,
    )
    assert seats_used(mission) == 2


def test_owner_public_id_set_on_create():
    owner = make_user("a@example.com")
    assert make_mission(owner).owner_public_id == owner.public_id


def test_member_row_carries_names_and_rank():
    owner = make_user("a@example.com")
    owner.first_name, owner.last_name, owner.rank = "John", "Smith", "SGT"
    owner.save()
    mission = make_mission(owner)
    row = MissionMember.objects.get(mission=mission, user=owner)
    assert (row.first_name, row.last_name, row.rank) == ("John", "Smith", "SGT")


def test_name_and_rank_change_updates_every_member_row():
    owner, other = make_user("a@example.com"), make_user("b@example.com")
    make_mission(owner, members=[other], name="One")
    make_mission(owner, members=[other], name="Two")
    other.first_name, other.last_name, other.rank = "Jane", "Doe", "CPT"
    other.save()
    rows = MissionMember.objects.filter(user=other)
    assert {(r.first_name, r.last_name, r.rank) for r in rows} == {("Jane", "Doe", "CPT")}


def test_rank_only_change_updates_every_member_row():
    owner, other = make_user("a@example.com"), make_user("b@example.com")
    make_mission(owner, members=[other], name="One")
    make_mission(owner, members=[other], name="Two")
    other.rank = "LT"
    other.save()
    rows = MissionMember.objects.filter(user=other)
    assert rows.count() == 2
    assert {row.rank for row in rows} == {"LT"}
