import pytest

from missions.identity import numbered, taken_callsigns
from missions.models import MissionMember
from missions.tests.conftest import make_mission, make_user

pytestmark = pytest.mark.django_db


def test_numbered_takes_the_lowest_free_number():
    assert numbered("HAWK", {"HAWK"}) == "HAWK 2"
    assert numbered("HAWK", {"HAWK", "HAWK 2", "HAWK 4"}) == "HAWK 3"


def test_numbered_shortens_a_long_callsign_to_fit_16():
    assert numbered("ABCDEFGHIJKLMNOP", {"ABCDEFGHIJKLMNOP"}) == "ABCDEFGHIJKLMN 2"
    assert numbered("ABCDEFGHIJKLM OP", {"ABCDEFGHIJKLM OP"}) == "ABCDEFGHIJKLM 2"


def test_a_member_row_shows_its_mission_values_else_the_account_s():
    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    m.rank = "SGT"
    m.save()
    mission = make_mission(owner, members=[m])
    row = MissionMember.objects.get(mission=mission, user=m)
    assert (row.callsign, row.rank) == ("HAWK", "SGT")
    row.mission_callsign, row.mission_rank = "GHOST", "LT"
    row.save()
    row.refresh_from_db()
    assert (row.callsign, row.rank) == ("GHOST", "LT")


def test_taken_callsigns_counts_other_active_members_only():
    owner = make_user("o@x.com", callsign="RAVEN")
    hawk = make_user("h@x.com", callsign="HAWK")
    kite = make_user("k@x.com", callsign="KITE")
    blank = make_user("b@x.com", callsign="")
    mission = make_mission(owner, members=[hawk, kite, blank])
    MissionMember.objects.filter(user=kite).update(state=MissionMember.State.DEPARTING)
    assert taken_callsigns(mission, excluding_user=hawk) == {"RAVEN"}
