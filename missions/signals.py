from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver

from accounts.models import User

from .lifecycle import end_mission
from .models import Mission, MissionMember


@receiver(pre_delete, sender=User, dispatch_uid="missions_end_owned_missions")
def end_owned_missions(sender, instance, **kwargs):
    """Deleting an account is the owner deleting their missions."""
    for mission in Mission.objects.filter(owner=instance, deleted_at__isnull=True):
        end_mission(mission, instance.public_id)


@receiver(post_delete, sender=MissionMember, dispatch_uid="missions_drop_empty_deleted")
def drop_empty_deleted_mission(sender, instance, **kwargs):
    """A deleted mission nobody is left to copy (e.g. its last departing member's account was
    purged) has nothing to wait for."""
    Mission.objects.filter(pk=instance.mission_id, deleted_at__isnull=False).exclude(
        members__isnull=False
    ).delete()
