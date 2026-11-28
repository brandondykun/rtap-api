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
