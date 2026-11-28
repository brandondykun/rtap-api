"""The mission event log: one row per change to a mission's shared data or membership.

Every write path calls `record` inside the transaction that makes the change, so a rolled-back
change leaves no event. Only what happened is logged: a create logs every value written, an
update logs exactly the columns written (none -> no event), a delete logs a snapshot taken
before the row goes.

Conventions:
- `actor_public_id`: the acting user's public ID; `actor_callsign` is the callsign they showed
  in that mission at the time (their member row's; the account's if they have no row).
- `subject_name`: the row's name at the time; for an `updated` event, before the change (a
  rename's new name is in `values`).
- `occurred_at`: an upload operation's edit time (ms), except a `created` event, dated when the
  row was made (its `created_at`); the server's clock for membership and invite actions.
- `invite` events: `subject_id` is the invite's id; `target_public_id` is always the invitee
  (for `accepted`/`declined` the invitee is also the actor).
- `join_request` events: like invites; `subject_id` is the request's id and `target_public_id`
  the requester (also the actor for `sent` and `cancelled` by them); an approver is the actor
  for `accepted`/`declined`.
- `member` events: `subject_id` is the member's public ID (stable across re-joins, and still
  meaningful after a force removal deletes the row); `target_public_id` is that member too,
  including `joined`/`left`/`account_deleted` where they are also the actor.
- `member` events' `subject_name` is the callsign the member shows in that mission.
- `member`/`callsign_changed`: whenever the callsign a mission shows for an active member
  changes, from any cause (not a new member's first one: `joined` carries it). Every event keeps
  the callsign of its time, so this links the two. `subject_name` is the old callsign; `fields`
  `["callsign"]` and `values` `{"callsign": new}`, plus `"note": "numbered"` when it was
  numbered automatically (the member is still the actor).
- An account purge logs `member`/`account_deleted` for each active membership of a mission the
  user doesn't own (owned missions log `mission`/`deleted`) and `invite`/`cancelled` for every
  pending invite to or from them, with the purged user as actor.
- Links removed by cascade when an item or overlay is deleted are logged as
  `map_item_overlay`/`deleted`; links cascaded away by a mission hard delete are not (the log
  goes with the mission).
"""

import time
from datetime import timedelta

from django.utils import timezone

from accounts.models import User

from .models import Mission, MissionEvent, MissionMember

MISSION = "mission"
MAP_ITEM = "map_item"
OVERLAY = "overlay"
MAP_ITEM_OVERLAY = "map_item_overlay"
MEMBER = "member"
INVITE = "invite"
JOIN_REQUEST = "join_request"

CREATED = "created"
UPDATED = "updated"
DELETED = "deleted"
SENT = "sent"
ACCEPTED = "accepted"
DECLINED = "declined"
CANCELLED = "cancelled"
JOINED = "joined"
LEFT = "left"
REMOVED = "removed"
FORCE_REMOVED = "force_removed"
ACCOUNT_DELETED = "account_deleted"
CALLSIGN_CHANGED = "callsign_changed"

SUBJECTS = (MISSION, MAP_ITEM, OVERLAY, MAP_ITEM_OVERLAY, INVITE, JOIN_REQUEST, MEMBER)

# The known actions per subject (the spec's table). Plain text in the database, not choices.
ACTIONS = {
    MISSION: (CREATED, UPDATED, DELETED),
    MAP_ITEM: (CREATED, UPDATED, DELETED),
    OVERLAY: (CREATED, UPDATED, DELETED),
    MAP_ITEM_OVERLAY: (CREATED, DELETED),
    INVITE: (SENT, ACCEPTED, DECLINED, CANCELLED),
    JOIN_REQUEST: (SENT, ACCEPTED, DECLINED, CANCELLED),
    MEMBER: (JOINED, LEFT, REMOVED, FORCE_REMOVED, ACCOUNT_DELETED, CALLSIGN_CHANGED),
}

# Written alongside every change; never reported as a changed field.
BOOKKEEPING = frozenset(
    {"updated_at", "created_at", "created_by", "updated_by", "field_times", "mission_id"}
)

_NAME_MAX = MissionEvent._meta.get_field("subject_name").max_length


def now_ms() -> int:
    return int(time.time() * 1000)


def changed(columns) -> list[str]:
    """The columns that count as a change (bookkeeping left out), in order."""
    return [column for column in columns if column not in BOOKKEEPING]


def snapshot(row, columns) -> dict:
    """The row's current values of `columns`, JSON-ready."""
    values = {}
    for column in columns:
        value = getattr(row, column)
        values[column] = (
            value if value is None or isinstance(value, int | float | str) else str(value)
        )
    return values


def shown_in(mission: Mission, public_id: str, account_callsign: str | None = None) -> str:
    """The callsign `public_id` shows in `mission` (their member row's), else the account's."""
    if not public_id:
        return ""
    shown = (
        MissionMember.objects.filter(mission_id=mission.pk, user__public_id=public_id)
        .values_list("callsign", flat=True)
        .first()
    )
    if shown is not None:
        return shown
    if account_callsign is not None:
        return account_callsign
    return (
        User.objects.filter(public_id=public_id)
        .values_list("preferred_callsign", flat=True)
        .first()
        or ""
    )


def record(
    mission: Mission,
    actor: User | str | None,
    *,
    subject: str,
    subject_id,
    action: str,
    occurred_at: int,
    fields=(),
    values=None,
    target_public_id: str = "",
    subject_name: str | None = "",
    item_kind: str | None = "",
    sidc: str | None = "",
) -> None:
    """Append one event. Call inside the transaction that makes the change."""
    if isinstance(actor, User):
        actor_public_id = actor.public_id
        actor_callsign = shown_in(mission, actor_public_id, actor.preferred_callsign)
    else:
        actor_public_id = actor or ""
        actor_callsign = shown_in(mission, actor_public_id)
    MissionEvent.objects.create(
        mission_id=mission.pk,
        actor_public_id=actor_public_id,
        actor_callsign=actor_callsign,
        occurred_at=occurred_at,
        subject=subject,
        subject_id=str(subject_id),
        action=action,
        fields=list(fields),
        values=dict(values or {}),
        target_public_id=target_public_id or "",
        subject_name=(subject_name or "")[:_NAME_MAX],
        item_kind=item_kind or "",
        sidc=sidc or "",
    )


def record_member(mission, actor, member: User, action: str) -> None:
    record(
        mission,
        actor,
        subject=MEMBER,
        subject_id=member.public_id,
        action=action,
        occurred_at=now_ms(),
        target_public_id=member.public_id,
        subject_name=shown_in(mission, member.public_id, member.preferred_callsign),
    )


def record_callsign_changed(mission, user: User, old: str, new: str, note: str = "") -> None:
    """What `mission` shows for `user` changed from `old` to `new`; `note` names an automatic
    change's reason ("numbered")."""
    values = {"callsign": new}
    if note:
        values["note"] = note
    record(
        mission,
        user,
        subject=MEMBER,
        subject_id=user.public_id,
        action=CALLSIGN_CHANGED,
        occurred_at=now_ms(),
        fields=["callsign"],
        values=values,
        target_public_id=user.public_id,
        subject_name=old,
    )


def record_invite(mission, actor, invite, action: str) -> None:
    invitee = invite.invited_user
    record(
        mission,
        actor,
        subject=INVITE,
        subject_id=invite.pk,
        action=action,
        occurred_at=now_ms(),
        target_public_id=invitee.public_id,
        subject_name=invitee.preferred_callsign,
    )


def record_join_request(mission, actor, join_request, action: str) -> None:
    requester = join_request.user
    record(
        mission,
        actor,
        subject=JOIN_REQUEST,
        subject_id=join_request.pk,
        action=action,
        occurred_at=now_ms(),
        target_public_id=requester.public_id,
        subject_name=requester.preferred_callsign,
    )


def prune(retention_days: int) -> int:
    """Delete events received before the retention limit; returns how many went."""
    cutoff = timezone.now() - timedelta(days=retention_days)
    deleted, _ = MissionEvent.objects.filter(received_at__lt=cutoff).delete()
    return deleted
