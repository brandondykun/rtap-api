"""Membership changes that end someone's access to a mission without losing their data.

A removed member, or a member of a mission its owner deletes, becomes `departing`: the mission
keeps syncing to them (read-only) until their device has copied it and acknowledges.

Every change here is logged (`missions.events`) in the same transaction.
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from live import hooks as live_hooks
from subscriptions import entitlements

from . import events, sharing
from .models import Mission, MissionDeparture, MissionMember

ENDED_DAYS = 30

# Departing rows kept for ENDED_DAYS whatever their devices acknowledge: the mission came off
# the server for its whole account (not paid for, or kept on the device), so every device of
# every member that comes online in that time copies it. The daily prune removes them.
COPY_WINDOW_REASONS = (MissionMember.Reason.NOT_COVERED, MissionMember.Reason.KEPT_ON_DEVICE)


def has_recent_departures(mission: Mission) -> bool:
    """Someone's ended-membership record is newer than 30 days: their other phones may still
    need the mission, so a deleted mission is kept (the daily prune removes it later)."""
    return MissionDeparture.objects.filter(
        mission=mission, at__gte=timezone.now() - timedelta(days=ENDED_DAYS)
    ).exists()


def _lock(mission_id) -> Mission | None:
    return Mission.objects.select_for_update().filter(pk=mission_id).first()


def record_departure(
    mission: Mission, user, reason: str, *, token=None, keep_copy: bool = True
) -> uuid.UUID:
    """Remember that the user's membership ended (upsert), so their other phones still copy the
    mission and show a notice after the member row is gone. Each departure gets a token (the
    phone's for a leave, else a new one), which is returned. Call inside the membership
    change's transaction."""
    token = token or uuid.uuid4()
    MissionDeparture.objects.update_or_create(
        mission=mission,
        user=user,
        defaults={"reason": reason, "at": timezone.now(), "token": token, "keep_copy": keep_copy},
    )
    return token


def delete_mission(mission: Mission, actor=None, *, occurred_at: int | None = None) -> None:
    """Delete a mission for its owner (`actor`, default the owner; a User or a public ID).

    With no member rows besides the owner's (active or departing) it is hard deleted. Otherwise
    it is soft deleted so the other devices can finish copying it: pending invites and join
    requests go, active members become departing, departing members keep their reason, and the
    owner's row goes.
    Logs the mission's `deleted` event (a hard delete takes it with the rest of the log).
    """
    with transaction.atomic():
        locked = _lock(mission.pk)
        if locked is None:
            return
        events.record(
            locked,
            actor if actor is not None else locked.owner,
            subject=events.MISSION,
            subject_id=locked.pk,
            action=events.DELETED,
            occurred_at=events.now_ms() if occurred_at is None else occurred_at,
            subject_name=locked.name,
        )
        others = locked.members.exclude(user_id=locked.owner_id)
        if not others.exists():
            mission_id = locked.pk  # delete() clears it
            locked.delete()
            live_hooks.mission_ended(mission_id)
            return
        live_hooks.mission_ended(locked.pk)
        locked.deleted_at = timezone.now()
        locked.save(update_fields=["deleted_at"])
        locked.invites.all().delete()
        locked.join_requests.all().delete()
        for member in others.filter(state=MissionMember.State.ACTIVE).select_related("user"):
            token = record_departure(locked, member.user, MissionDeparture.Reason.MISSION_DELETED)
            MissionMember.objects.filter(pk=member.pk).update(
                state=MissionMember.State.DEPARTING,
                departure_reason=MissionMember.Reason.MISSION_DELETED,
                departed_at=timezone.now(),
                departure_token=token,
            )
        locked.members.filter(user_id=locked.owner_id).delete()


def take_off_server(mission: Mission, reason: str) -> bool:
    """Take a mission off the server for everyone (`reason`: `not_covered` or `kept_on_device`).

    Soft deletes it, never a hard delete, even with only the owner as a member: pending invites
    and join requests go, and every active member row, the owner's included, becomes departing
    with `reason` and a fresh departure token, so each device copies the mission (a row already
    departing keeps its own reason and token, so a copy made under it isn't made twice). Those
    rows keep
    syncing for ENDED_DAYS whatever the devices acknowledge (`COPY_WINDOW_REASONS`); the daily
    prune then removes them and the mission. Already deleted: nothing happens. For `not_covered`
    the cover is checked again under the lock (`entitlements.is_paid_for`), so a purchase that
    lands during a sweep keeps the mission. True when it was taken off.
    """
    with transaction.atomic():
        locked = _lock(mission.pk)
        if locked is None or locked.deleted_at is not None:
            return False
        if reason == MissionMember.Reason.NOT_COVERED and entitlements.is_paid_for(locked):
            return False
        live_hooks.mission_ended(locked.pk)
        now = timezone.now()
        locked.deleted_at = now
        locked.save(update_fields=["deleted_at"])
        locked.invites.all().delete()
        locked.join_requests.all().delete()
        for member in locked.members.filter(state=MissionMember.State.ACTIVE).select_related(
            "user"
        ):
            token = record_departure(locked, member.user, reason)
            MissionMember.objects.filter(pk=member.pk).update(
                state=MissionMember.State.DEPARTING,
                departure_reason=reason,
                departed_at=now,
                departure_token=token,
            )
    return True


def remove_member(mission: Mission, member: MissionMember, *, force: bool, actor=None) -> None:
    """Force deletes the row; otherwise the member departs and keeps a read-only copy coming.
    `actor` (default the owner) is logged as having removed them."""
    with transaction.atomic():
        locked = _lock(mission.pk)
        if locked is None:
            return
        events.record_member(
            locked,
            actor if actor is not None else locked.owner,
            member.user,
            events.FORCE_REMOVED if force else events.REMOVED,
        )
        token = record_departure(
            locked,
            member.user,
            MissionDeparture.Reason.FORCE_REMOVED if force else MissionDeparture.Reason.REMOVED,
        )
        live_hooks.member_left(locked.pk, member.user.public_id)
        if force:
            member.delete()
        else:
            member.state = MissionMember.State.DEPARTING
            member.departure_reason = MissionMember.Reason.REMOVED
            member.departed_at = timezone.now()
            member.departure_token = token
            member.save(
                update_fields=["state", "departure_reason", "departed_at", "departure_token"]
            )
        sharing.players_changed(locked.pk)


def leave_mission(mission: Mission, user, *, token, keep_copy: bool) -> bool:
    """An active non-owner member leaves (the row goes at once), with the phone's departure
    `token` and whether they kept a copy. False if they weren't a member."""
    with transaction.atomic():
        locked = _lock(mission.pk)
        if locked is None:
            return False
        membership = MissionMember.objects.filter(
            mission=locked, user=user, state=MissionMember.State.ACTIVE
        ).first()
        if membership is None:
            return False
        # Logged while the row is there, so it names them by their callsign in this mission.
        events.record_member(locked, user, user, events.LEFT)
        live_hooks.member_left(locked.pk, user.public_id)
        membership.delete()
        record_departure(
            locked, user, MissionDeparture.Reason.LEFT, token=token, keep_copy=keep_copy
        )
        sharing.players_changed(locked.pk)
        return True


def acknowledge_departure(user, mission_id) -> None:
    """The user's device has copied the mission. Idempotent; a row that is active again (the
    user was re-invited and rejoined) is left alone.

    Not logged: the membership already ended (and was logged) when the member was removed or
    the mission deleted; this only lets the departing device stop receiving the mission.

    A row departing for a reason in `COPY_WINDOW_REASONS` is kept: the account's other devices
    may still need the mission, and the daily prune removes it after ENDED_DAYS."""
    with transaction.atomic():
        mission = _lock(mission_id)
        if mission is None:
            return
        MissionMember.objects.filter(
            mission=mission, user=user, state=MissionMember.State.DEPARTING
        ).exclude(departure_reason__in=COPY_WINDOW_REASONS).delete()
        if (
            mission.deleted_at is not None
            and not mission.members.exists()
            and not has_recent_departures(mission)
        ):
            mission.delete()
