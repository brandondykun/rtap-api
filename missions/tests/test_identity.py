import pytest
from django.db import transaction

from missions.identity import numbered, taken_callsigns
from missions.lifecycle import _lock
from missions.membership import join_mission
from missions.models import MissionEvent, MissionInvite, MissionMember
from missions.tests.conftest import client_for, make_mission, make_user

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


# --- Clashes, account changes and events ---------------------------------------------------


def row(mission, user):
    return MissionMember.objects.get(mission=mission, user=user)


def shown(member):
    member.refresh_from_db()
    return (member.callsign, member.callsign_note)


def events_in(mission, after=0):
    return [
        (e.action, e.subject_name, e.values)
        for e in MissionEvent.objects.filter(mission=mission, id__gt=after).order_by("id")
    ]


def last_event_id():
    latest = MissionEvent.objects.order_by("-id").first()
    return latest.id if latest else 0


def accept_invite(mission, user):
    invite = MissionInvite.objects.create(
        mission=mission, invited_user=user, invited_by=mission.owner
    )
    res = client_for(user).post(f"/api/v1/invites/{invite.pk}/accept/")
    assert res.status_code == 200, res.json()


def rejoin(mission, user):
    with transaction.atomic():
        join_mission(_lock(mission.pk), user, actor=user)


def rename(user, callsign):
    user.preferred_callsign = callsign
    user.save()


def test_numbered_counts_past_9_with_a_three_character_suffix():
    base = "ABCDEFGHIJKLMNOP"
    taken = {base} | {f"ABCDEFGHIJKLMN {n}" for n in range(2, 10)}
    assert numbered(base, taken) == "ABCDEFGHIJKLM 10"


def test_joining_with_a_taken_callsign_is_numbered_in_order():
    owner = make_user("o@x.com", callsign="HAWK")
    a, b = make_user("a@x.com", callsign="HAWK"), make_user("b@x.com", callsign="HAWK")
    mission = make_mission(owner)
    mark = last_event_id()
    accept_invite(mission, a)
    accept_invite(mission, b)
    assert shown(row(mission, a)) == ("HAWK 2", "numbered")
    assert shown(row(mission, b)) == ("HAWK 3", "numbered")
    joined = MissionEvent.objects.filter(mission=mission, id__gt=mark, action="joined")
    assert [e.subject_name for e in joined.order_by("id")] == ["HAWK 2", "HAWK 3"]
    assert [e.actor_callsign for e in joined.order_by("id")] == ["HAWK 2", "HAWK 3"]
    assert not MissionEvent.objects.filter(mission=mission, action="callsign_changed").exists()


def test_joining_with_a_free_callsign_uses_the_account_s():
    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    mission = make_mission(owner)
    accept_invite(mission, m)
    assert shown(row(mission, m)) == ("HAWK", "")


def test_rejoining_keeps_a_free_hand_set_callsign_and_drops_a_taken_one():
    owner = make_user("o@x.com", callsign="RAVEN")
    m, n = make_user("m@x.com", callsign="HAWK"), make_user("n@x.com", callsign="KITE")
    mission = make_mission(owner, members=[m, n])
    for user in (m, n):
        member = row(mission, user)
        member.mission_callsign, member.mission_rank = "GHOST" if user is m else "SHADE", "LT"
        member.state = MissionMember.State.DEPARTING
        member.save()
    rejoin(mission, m)
    assert shown(row(mission, m)) == ("GHOST", "")
    assert row(mission, m).rank == "LT"
    # Someone else took SHADE meanwhile.
    taker = row(mission, owner)
    taker.mission_callsign = "SHADE"
    taker.save()
    rejoin(mission, n)
    # SHADE is dropped and the plain join rule applies: KITE is free.
    member = row(mission, n)
    assert shown(member) == ("KITE", "")
    assert member.mission_callsign == ""
    assert member.rank == "LT"


def test_rejoining_with_a_taken_hand_set_callsign_numbers_the_account_s_if_taken():
    owner = make_user("o@x.com", callsign="RAVEN")
    m, k = make_user("m@x.com", callsign="KITE"), make_user("k@x.com", callsign="KITE")
    mission = make_mission(owner, members=[m])
    member = row(mission, m)
    member.mission_callsign, member.mission_rank = "SHADE", "LT"
    member.state = MissionMember.State.DEPARTING
    member.save()
    # Meanwhile the owner took SHADE and another KITE joined.
    taker = row(mission, owner)
    taker.mission_callsign = "SHADE"
    taker.save()
    accept_invite(mission, k)
    assert shown(row(mission, k)) == ("KITE", "")
    rejoin(mission, m)
    # Numbered from the account callsign, the one the notes name, not from SHADE.
    assert shown(row(mission, m)) == ("KITE 2", "numbered")
    assert row(mission, m).rank == "LT"


def test_an_account_change_follows_where_free_and_keeps_the_old_one_where_taken():
    owner = make_user("o@x.com", callsign="RAVEN")
    m, viper = make_user("m@x.com", callsign="HAWK"), make_user("v@x.com", callsign="VIPER")
    a, b = make_mission(owner, members=[m]), make_mission(owner, members=[m, viper])
    mark = last_event_id()
    rename(m, "VIPER")
    assert shown(row(a, m)) == ("VIPER", "")
    assert shown(row(b, m)) == ("HAWK", "kept")
    assert row(b, m).mission_callsign == "HAWK"
    assert events_in(a, mark) == [("callsign_changed", "HAWK", {"callsign": "VIPER"})]
    assert events_in(b, mark) == []


def test_a_hand_set_mission_callsign_ignores_account_changes():
    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    a = make_mission(owner, members=[m])
    member = row(a, m)
    member.mission_callsign = "GHOST"
    member.save()
    mark = last_event_id()
    rename(m, "VIPER")
    assert shown(row(a, m)) == ("GHOST", "")
    assert events_in(a, mark) == []


def test_an_automatic_callsign_follows_the_account():
    owner, m = make_user("o@x.com", callsign="HAWK"), make_user("m@x.com", callsign="HAWK")
    raven = make_user("r@x.com", callsign="RAVEN")
    a = make_mission(owner)
    accept_invite(a, m)
    accept_invite(a, raven)
    assert shown(row(a, m)) == ("HAWK 2", "numbered")
    mark = last_event_id()
    rename(m, "KITE")
    assert shown(row(a, m)) == ("KITE", "")
    assert events_in(a, mark) == [("callsign_changed", "HAWK 2", {"callsign": "KITE"})]
    # KITE is no longer automatic, so a clash now keeps it.
    mark = last_event_id()
    rename(m, "RAVEN")
    assert shown(row(a, m)) == ("KITE", "kept")
    assert events_in(a, mark) == []
    # kept is automatic too: it follows, and is numbered when taken.
    mark = last_event_id()
    rename(m, "HAWK")
    assert shown(row(a, m)) == ("HAWK 2", "numbered")
    assert events_in(a, mark) == [
        ("callsign_changed", "KITE", {"callsign": "HAWK 2", "note": "numbered"})
    ]


def test_an_automatic_callsign_numbered_again_on_a_taken_account_change():
    owner, m = make_user("o@x.com", callsign="HAWK"), make_user("m@x.com", callsign="HAWK")
    raven = make_user("r@x.com", callsign="RAVEN")
    a = make_mission(owner)
    accept_invite(a, m)
    accept_invite(a, raven)
    mark = last_event_id()
    rename(m, "RAVEN")
    assert shown(row(a, m)) == ("RAVEN 2", "numbered")
    [event] = MissionEvent.objects.filter(mission=a, id__gt=mark)
    assert (event.actor_public_id, event.actor_callsign) == (m.public_id, "RAVEN 2")
    assert (event.subject_name, event.values) == (
        "HAWK 2",
        {"callsign": "RAVEN 2", "note": "numbered"},
    )


def test_a_clash_going_away_changes_nothing_on_a_names_only_save():
    owner, m = make_user("o@x.com", callsign="HAWK"), make_user("m@x.com", callsign="HAWK")
    a = make_mission(owner)
    accept_invite(a, m)
    rename(owner, "RAVEN")
    m.first_name = "Jo"
    m.save()
    assert shown(row(a, m)) == ("HAWK 2", "numbered")
    assert row(a, m).first_name == "Jo"


def test_rank_follows_the_account_only_without_a_mission_rank():
    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    a, b = make_mission(owner, members=[m]), make_mission(owner, members=[m])
    member = row(b, m)
    member.mission_rank = "LT"
    member.save()
    m.rank = "SGT"
    m.save()
    assert (row(a, m).rank, row(b, m).rank) == ("SGT", "LT")


def test_events_name_the_actor_by_their_callsign_in_that_mission():
    from missions.tests.test_events import make_item

    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    a = make_mission(owner, members=[m])
    member = row(a, m)
    member.mission_callsign = "GHOST"
    member.save()
    mark = last_event_id()
    make_item(client_for(m), a)
    [item_event] = MissionEvent.objects.filter(mission=a, id__gt=mark, subject="map_item")
    assert item_event.actor_callsign == "GHOST"


def test_member_events_name_the_member_by_their_callsign_in_that_mission():
    from missions.tests.conftest import leave

    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    a = make_mission(owner, members=[m])
    member = row(a, m)
    member.mission_callsign = "GHOST"
    member.save()
    mark = last_event_id()
    assert leave(m, a).status_code == 204
    [left] = MissionEvent.objects.filter(mission=a, id__gt=mark, action="left")
    assert (left.subject_name, left.actor_callsign) == ("GHOST", "GHOST")


def _settle_duplicates():
    import importlib

    from django.apps import apps

    module = importlib.import_module("missions.migrations.0012_settle_duplicate_callsigns")
    module.settle_duplicates(apps, None)


def test_settling_existing_duplicates_keeps_owner_then_earliest():
    from datetime import timedelta

    from django.utils import timezone

    owner = make_user("o@x.com", callsign="HAWK")
    m1, m2 = make_user("m1@x.com", callsign="HAWK"), make_user("m2@x.com", callsign="HAWK")
    mission = make_mission(owner, members=[m2, m1])
    start = timezone.now()
    MissionMember.objects.filter(user=owner).update(joined_at=start + timedelta(minutes=5))
    MissionMember.objects.filter(user=m1).update(joined_at=start)
    MissionMember.objects.filter(user=m2).update(joined_at=start + timedelta(minutes=1))
    mark = last_event_id()
    _settle_duplicates()
    rows = [row(mission, u) for u in (owner, m1, m2)]
    assert [shown(r) for r in rows] == [
        ("HAWK", ""),
        ("HAWK 2", "numbered"),
        ("HAWK 3", "numbered"),
    ]
    changed = MissionEvent.objects.filter(mission=mission, id__gt=mark).order_by("id")
    assert [
        (e.action, e.subject_id, e.actor_public_id, e.actor_callsign, e.subject_name, e.values)
        for e in changed
    ] == [
        (
            "callsign_changed",
            m1.public_id,
            m1.public_id,
            "HAWK 2",
            "HAWK",
            {"callsign": "HAWK 2", "note": "numbered"},
        ),
        (
            "callsign_changed",
            m2.public_id,
            m2.public_id,
            "HAWK 3",
            "HAWK",
            {"callsign": "HAWK 3", "note": "numbered"},
        ),
    ]


def test_settling_tidies_repeated_spaces_and_skips_departing_members():
    from accounts.models import User

    owner = make_user("o@x.com", callsign="HAWK")
    m = make_user("m@x.com", callsign="HAWK")
    gone = make_user("g@x.com", callsign="HAWK")
    mission = make_mission(owner, members=[m, gone])
    User.objects.filter(pk=m.pk).update(preferred_callsign="HAWK  2")
    MissionMember.objects.filter(user=m).update(callsign="HAWK  2")
    MissionMember.objects.filter(user=gone).update(state=MissionMember.State.DEPARTING)
    mark = last_event_id()
    _settle_duplicates()
    m.refresh_from_db()
    assert m.preferred_callsign == "HAWK 2"
    assert shown(row(mission, m)) == ("HAWK 2", "")
    assert shown(row(mission, gone)) == ("HAWK", "")
    assert events_in(mission, mark) == []


def test_a_first_callsign_after_a_blank_one_is_not_logged_and_is_numbered_if_taken():
    owner = make_user("o@x.com", callsign="HAWK")
    m, n = make_user("m@x.com", callsign=""), make_user("n@x.com", callsign="")
    a = make_mission(owner, members=[m, n])
    mark = last_event_id()
    rename(m, "KITE")
    rename(n, "HAWK")
    assert shown(row(a, m)) == ("KITE", "")
    assert shown(row(a, n)) == ("HAWK 2", "numbered")
    assert events_in(a, mark) == []


def test_settling_never_numbers_into_a_callsign_a_later_member_already_shows():
    from datetime import timedelta

    from django.utils import timezone

    owner = make_user("o@x.com", callsign="HAWK")
    m1, m2 = make_user("m1@x.com", callsign="HAWK"), make_user("m2@x.com", callsign="HAWK 2")
    mission = make_mission(owner, members=[m1, m2])
    start = timezone.now()
    for minutes, user in enumerate((owner, m1, m2)):
        MissionMember.objects.filter(user=user).update(joined_at=start + timedelta(minutes=minutes))
    mark = last_event_id()
    _settle_duplicates()
    assert [shown(row(mission, u)) for u in (owner, m1, m2)] == [
        ("HAWK", ""),
        ("HAWK 3", "numbered"),
        ("HAWK 2", ""),
    ]
    assert events_in(mission, mark) == [
        ("callsign_changed", "HAWK", {"callsign": "HAWK 3", "note": "numbered"})
    ]


# --- When a note was set (so a phone can tell old notes from new) ------------------------------


def test_a_note_carries_when_it_was_set_and_loses_it_when_cleared():
    owner = make_user("o@x.com", callsign="HAWK")
    m, viper = make_user("m@x.com", callsign="HAWK"), make_user("v@x.com", callsign="VIPER")
    mission = make_mission(owner)
    accept_invite(mission, m)
    numbered_row = row(mission, m)
    assert numbered_row.callsign_note == "numbered"
    assert numbered_row.callsign_note_at is not None
    first = numbered_row.callsign_note_at

    other = make_mission(owner, members=[m, viper])
    rename(m, "VIPER")
    kept = row(other, m)
    assert kept.callsign_note == "kept"
    assert kept.callsign_note_at is not None

    rename(m, "KITE")
    assert row(other, m).callsign_note == ""
    assert row(other, m).callsign_note_at is None
    assert row(mission, m).callsign_note == ""
    assert row(mission, m).callsign_note_at is None
    assert first is not None


def test_a_hand_set_callsign_has_no_note_time():
    owner, m = make_user("o@x.com", callsign="RAVEN"), make_user("m@x.com", callsign="HAWK")
    mission = make_mission(owner)
    accept_invite(mission, m)
    res = client_for(m).patch(
        f"/api/v1/missions/{mission.pk}/me/", {"callsign": "GHOST"}, format="json"
    )
    assert res.status_code == 200, res.json()
    assert row(mission, m).callsign_note == ""
    assert row(mission, m).callsign_note_at is None
