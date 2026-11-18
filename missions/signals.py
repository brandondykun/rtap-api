from django.db.models import Q
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver

from accounts.models import User

from . import deleted_rows, events
from .lifecycle import end_mission
from .models import MapItemOverlay, MapItemOverlayAlias, Mission, MissionInvite, MissionMember


@receiver(pre_delete, sender=User, dispatch_uid="missions_end_owned_missions")
def end_owned_missions(sender, instance, **kwargs):
    """Deleting an account is the owner deleting their missions."""
    for mission in Mission.objects.filter(owner=instance, deleted_at__isnull=True):
        end_mission(mission, instance.public_id)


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
    Mission.objects.filter(pk=instance.mission_id, deleted_at__isnull=False).exclude(
        members__isnull=False
    ).delete()


def _record_deleted_row(sender, instance, **kwargs):
    table = deleted_rows.TABLES[sender]
    if sender is Mission:
        # Children's post_delete runs first, so this also drops the cascade's entries.
        deleted_rows.collapse_mission(instance.pk)
        deleted_rows.record(table, instance.pk, instance.pk)
        return
    if sender is MapItemOverlayAlias:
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
    deleted_rows.record(table, instance.pk, mission_id)


for _model, _table in deleted_rows.TABLES.items():
    post_delete.connect(
        _record_deleted_row, sender=_model, dispatch_uid=f"missions_record_{_table}"
    )
