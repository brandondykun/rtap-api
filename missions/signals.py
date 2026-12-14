from collections.abc import Mapping
from contextvars import ContextVar
from types import MappingProxyType

from django.db.models import Q, QuerySet
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver

from accounts.models import User
from subscriptions.models import Subscription

from . import deleted_rows, events, identity, inbox
from .lifecycle import delete_mission, has_recent_departures
from .models import (
    MapItemOverlay,
    MapItemOverlayAlias,
    Mission,
    MissionInvite,
    MissionJoinRequest,
    MissionMember,
)
from .sharing import host_cover_changed


@receiver(pre_delete, sender=User, dispatch_uid="missions_end_owned_missions")
def end_owned_missions(sender, instance, **kwargs):
    """Deleting an account is the owner deleting their missions."""
    for mission in Mission.objects.filter(owner=instance, deleted_at__isnull=True):
        delete_mission(mission, instance.public_id)


@receiver(pre_save, sender=User, dispatch_uid="missions_note_account_callsign")
def note_account_callsign(sender, instance, **kwargs):
    """Remember the stored account callsign, so the save can tell whether it changed."""
    update_fields = kwargs.get("update_fields")
    skip = not instance.pk or (
        update_fields is not None and "preferred_callsign" not in update_fields
    )
    instance._callsign_before_save = (
        None
        if skip
        else User.objects.filter(pk=instance.pk)
        .values_list("preferred_callsign", flat=True)
        .first()
    )


@receiver(post_save, sender=User, dispatch_uid="missions_sync_member_callsign")
def sync_member_identity(sender, instance, created, **kwargs):
    """Member rows carry the user's names, and their rank unless the mission has its own, for
    sync; a new account callsign follows into each mission where it doesn't clash
    (`identity.follow_account`, which logs it where what the mission shows changes)."""
    if created:
        return
    MissionMember.objects.filter(user=instance).filter(
        ~Q(first_name=instance.first_name) | ~Q(last_name=instance.last_name)
    ).update(first_name=instance.first_name, last_name=instance.last_name)
    MissionMember.objects.filter(user=instance, mission_rank="").exclude(rank=instance.rank).update(
        rank=instance.rank
    )
    old = getattr(instance, "_callsign_before_save", None)
    if old is not None:
        identity.follow_account(instance, old)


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


@receiver(post_save, sender=Subscription, dispatch_uid="missions_cover_saved")
@receiver(post_delete, sender=Subscription, dispatch_uid="missions_cover_deleted")
def cover_changed(sender, instance, **kwargs):
    """A host's subscription or Op Pass changed: when their running missions stop follows
    (synced)."""
    host_cover_changed(instance.user_id)


def _own_change(origin, model) -> bool:
    """Whether a delete started with the invite or request itself (one, or a queryset of them),
    not a cascade from its user or mission: those stamp nobody (a user being deleted can't take
    a new inbox row, and a mission deleted outright has no pending lists to show)."""
    if isinstance(origin, model):
        return True
    return isinstance(origin, QuerySet) and origin.model is model


@receiver(post_save, sender=MissionInvite, dispatch_uid="missions_inbox_invite_saved")
@receiver(post_save, sender=MissionJoinRequest, dispatch_uid="missions_inbox_request_saved")
def stamp_inbox_on_save(sender, instance, **kwargs):
    """A new or answered invite or request: tell the people whose lists it changes."""
    user_id = instance.invited_user_id if sender is MissionInvite else instance.user_id
    inbox.stamp_for(instance.mission_id, user_id)


@receiver(post_delete, sender=MissionInvite, dispatch_uid="missions_inbox_invite_deleted")
@receiver(post_delete, sender=MissionJoinRequest, dispatch_uid="missions_inbox_request_deleted")
def stamp_inbox_on_delete(sender, instance, origin=None, **kwargs):
    """A cancelled, accepted or declined invite or request goes: the same people."""
    if not _own_change(origin, sender):
        return
    user_id = instance.invited_user_id if sender is MissionInvite else instance.user_id
    inbox.stamp_for(instance.mission_id, user_id)
