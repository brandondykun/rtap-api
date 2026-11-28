"""What a mission shows for a member, and how clashing callsigns are numbered."""

NUMBERED = "numbered"
KEPT = "kept"

CALLSIGN_MAX = 16


def shown_callsign(member) -> str:
    return member.mission_callsign or member.user.preferred_callsign


def shown_rank(member) -> str:
    return member.mission_rank or member.user.rank


def taken_callsigns(mission, *, excluding_user) -> set[str]:
    """Callsigns shown by the mission's other active members (blanks dropped)."""
    from .models import MissionMember

    shown = (
        MissionMember.objects.filter(mission=mission, state=MissionMember.State.ACTIVE)
        .exclude(user=excluding_user)
        .values_list("callsign", flat=True)
    )
    return {callsign for callsign in shown if callsign}


def numbered(base: str, taken: set[str]) -> str:
    """`base` with the lowest free number from 2 (HAWK 2), shortened to fit 16 characters."""
    n = 2
    while True:
        suffix = f" {n}"
        candidate = f"{base[: CALLSIGN_MAX - len(suffix)].rstrip()}{suffix}"
        if candidate not in taken:
            return candidate
        n += 1


def settle_join(member) -> None:
    """Give a member who just became active a callsign no other active member shows.

    A callsign they set themselves (no note) is kept if free. Otherwise (none, an automatic one,
    or a hand-set one taken meanwhile) the account's is used, numbered if taken: the notes name
    the account callsign as the clash. Their mission rank is kept. Call with the mission locked,
    before `joined` is logged (it carries the result). Logs nothing."""
    taken = taken_callsigns(member.mission, excluding_user=member.user)
    hand_set = member.mission_callsign and not member.callsign_note
    if hand_set and member.mission_callsign not in taken:
        member.callsign_note = ""
    else:
        account = member.user.preferred_callsign
        if account and account in taken:
            member.mission_callsign, member.callsign_note = numbered(account, taken), NUMBERED
        else:
            member.mission_callsign, member.callsign_note = "", ""
    member.save(update_fields=["mission_callsign", "callsign_note"])


def follow_account(user, old_callsign: str) -> None:
    """The account callsign changed from `old_callsign`: carry it into each live mission the
    user is active in, where it doesn't clash, logging `callsign_changed` where what the mission
    shows changes. Rows elsewhere (departing, deleted missions) just show the account's."""
    from django.db import transaction

    from . import events
    from .lifecycle import _lock
    from .models import MissionMember

    new = user.preferred_callsign
    if new == old_callsign:
        return
    with transaction.atomic():
        MissionMember.objects.filter(user=user, mission_callsign="").exclude(
            state=MissionMember.State.ACTIVE, mission__deleted_at__isnull=True
        ).exclude(callsign=new).update(callsign=new)
        mission_ids = sorted(
            MissionMember.objects.filter(
                user=user, state=MissionMember.State.ACTIVE, mission__deleted_at__isnull=True
            ).values_list("mission_id", flat=True)
        )
        for mission_id in mission_ids:
            mission = _lock(mission_id)
            member = (
                MissionMember.objects.filter(
                    mission=mission, user=user, state=MissionMember.State.ACTIVE
                )
                .select_related("user", "mission")
                .first()
            )
            if mission is None or mission.deleted_at is not None or member is None:
                continue
            member.user = user
            if member.mission_callsign and not member.callsign_note:
                continue  # set by them: never changes with the account
            before = member.callsign
            taken = taken_callsigns(mission, excluding_user=user)
            if not new or new not in taken:
                member.mission_callsign, member.callsign_note = "", ""
            elif member.callsign_note or not before:
                # Automatic, or nothing to keep: numbered from the new one.
                member.mission_callsign, member.callsign_note = numbered(new, taken), NUMBERED
            else:
                member.mission_callsign, member.callsign_note = before, KEPT
            member.save(update_fields=["mission_callsign", "callsign_note"])
            # A first callsign (none shown before) isn't a change, as before.
            if before and member.callsign != before:
                note = NUMBERED if member.callsign_note == NUMBERED else ""
                events.record_callsign_changed(mission, user, before, member.callsign, note=note)
