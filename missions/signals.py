from collections.abc import Mapping
from contextvars import ContextVar
from types import MappingProxyType

from django.db.models import Q
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver

from accounts.models import User

from . import deleted_rows, events
from .lifecycle import end_mission, has_recent_departures
from .models import MapItemOverlay, MapItemOverlayAlias, Mission, MissionInvite, MissionMember


@receiver(pre_delete, sender=User, dispatch_uid="missions_end_owned_missions")
def end_owned_missions(sender, instance, **kwargs):
    """Deleting an account is the owner deleting their missions."""
    for mission in Mission.objects.filter(owner=instance, deleted_at__isnull=True):
        end_mission(mission, instance.public_id)


@receiver(post_save, sender=User, dispatch_uid="missions_sync_member_callsign")
def sync_member_identity(sender, instance, created, **kwargs):
    """Member rows carry the user's callsign, names and rank for sync; keep them current, and log
    a callsign change in each mission they're active in."""
    if created:
        return
    callsign = instance.preferred_callsign
    # A new callsign is logged in each live mission they're active in, before the rows take it.
    renamed = (
        MissionMember.objects.filter(
            user=instance, state=MissionMember.State.ACTIVE, mission__deleted_at__isnull=True
        )
        .exclude(callsign=callsign)
        .exclude(callsign="")
        .select_related("mission")
    )
    for member in renamed:
        events.record_callsign_changed(member.mission, instance, member.callsign)
    MissionMember.objects.filter(user=instance).filter(
        ~Q(callsign=callsign)
        | ~Q(first_name=instance.first_name)
        | ~Q(last_name=instance.last_name)
        | ~Q(rank=instance.rank)
    ).update(
        callsign=callsign,
        first_name=instance.first_name,
        last_name=instance.last_name,
        rank=instance.rank,
    )


@receiver(pre_delete, sender=User, dispatch_uid="missions_log_account_deleted")
def log_account_deleted(sender, instance, **kwargs):
    """The purge cascades away the user's memberships and pending invites: log each one.

    Runs after `end_owned_missions` (connected first), so owned missions are already ended and
    logged. Departing rows aren't memberships and log nothing."""
    memberships = (
        MissionMember.objects.filter(
            user=instance, state=MissionMember.State.ACTIVE, mission__deleted_at__isnull=True
        )
        .exclude(mission__owner=instance)
        .select_related("mission")
    )
    for membership in memberships:
        events.record_member(
            membership.mission, instance.public_id, instance, events.ACCOUNT_DELETED
        )
    invites = (
        MissionInvite.objects.filter(Q(invited_user=instance) | Q(invited_by=instance))
        .select_related("mission", "invited_user")
        .order_by("created_at", "pk")
    )
    for invite in invites:
        events.record_invite(invite.mission, instance.public_id, invite, events.CANCELLED)


@receiver(post_delete, sender=MissionMember, dispatch_uid="missions_drop_empty_deleted")
def drop_empty_deleted_mission(sender, instance, **kwargs):
    """A deleted mission nobody is left to copy (e.g. its last departing member's account was
    purged) has nothing to wait for."""
    mission = (
        Mission.objects.filter(pk=instance.mission_id, deleted_at__isnull=False)
        .exclude(members__isnull=False)
        .first()
    )
    if mission is not None and not has_recent_departures(mission):
        mission.delete()


# Missions being fully deleted, each with the origins (the object or queryset whose delete()
# started it) of the deletes in progress. A child deleted by one of those deletes isn't
# recorded on its own: the mission's single entry covers it.
# Never mutated in place: each change sets a new mapping.
_missions_being_deleted: ContextVar[Mapping] = ContextVar(
    "missions_being_deleted", default=MappingProxyType({})
)


def _deleting(origin, mission_id=None) -> bool:
    """`origin`'s delete is fully deleting `mission_id` (or, without one, some mission)."""
    if origin is None:
        return False
    marks = _missions_being_deleted.get()
    groups = marks.values() if mission_id is None else [marks.get(mission_id, ())]
    return any(o is origin for origins in groups for o in origins)


@receiver(pre_delete, sender=Mission, dispatch_uid="missions_mark_mission_deleting")
def mark_mission_deleting(sender, instance, origin=None, **kwargs):
    marks = _missions_being_deleted.get()
    _missions_being_deleted.set({**marks, instance.pk: (*marks.get(instance.pk, ()), origin)})


def _unmark_mission_deleting(mission_id, origin) -> None:
    marks = dict(_missions_being_deleted.get())
    rest = tuple(o for o in marks.pop(mission_id, ()) if o is not origin)
    if rest:
        marks[mission_id] = rest
    _missions_being_deleted.set(marks)


def _record_deleted_row(sender, instance, origin=None, **kwargs):
    table = deleted_rows.TABLES[sender]
    if sender is Mission:
        try:
            # Children deleted earlier one by one were recorded: drop their entries too.
            deleted_rows.collapse_mission(instance.pk)
            deleted_rows.record(table, instance.pk, instance.pk)
        finally:
            _unmark_mission_deleting(instance.pk, origin)
        return
    if sender is MapItemOverlayAlias:
        if _deleting(origin):
            return  # its link's mission is being deleted by this same delete
        # The link may already be gone in a cascade.
        mission_id = (
            MapItemOverlay.objects.filter(pk=instance.link_id)
            .values_list("mission_id", flat=True)
            .first()
        )
        if mission_id is None:
            return
    else:
        mission_id = instance.mission_id
        if _deleting(origin, mission_id):
            return  # the mission is being deleted by this same delete
    deleted_rows.record(table, instance.pk, mission_id)


for _model, _table in deleted_rows.TABLES.items():
    post_delete.connect(
        _record_deleted_row, sender=_model, dispatch_uid=f"missions_record_{_table}"
    )
