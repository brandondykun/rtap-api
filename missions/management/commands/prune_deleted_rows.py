from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.site_settings import get_site_settings
from missions import deleted_rows
from missions.lifecycle import COPY_WINDOW_REASONS, ENDED_DAYS
from missions.models import Mission, MissionDeparture, MissionMember

DEPARTURE_RETENTION_DAYS = 180


class Command(BaseCommand):
    help = (
        "Delete deleted-row ids older than the site's retention limit, and ended-membership"
        " records older than 180 days. Ends the copy window of missions taken off the server"
        " (their departing rows after 30 days), then removes deleted missions nobody needs."
    )

    def handle(self, *args, **options):
        count = deleted_rows.prune(get_site_settings().deleted_ids_retention_days)
        self.stdout.write(f"Pruned {count} deleted ids.")
        cutoff = timezone.now() - timedelta(days=DEPARTURE_RETENTION_DAYS)
        ended, _ = MissionDeparture.objects.filter(at__lt=cutoff).delete()
        self.stdout.write(f"Pruned {ended} ended memberships.")
        recent = timezone.now() - timedelta(days=ENDED_DAYS)
        copied, _ = MissionMember.objects.filter(
            state=MissionMember.State.DEPARTING,
            departure_reason__in=COPY_WINDOW_REASONS,
            departed_at__lt=recent,
        ).delete()
        self.stdout.write(f"Pruned {copied} departing rows past their copy window.")
        gone = Mission.objects.filter(deleted_at__isnull=False, members__isnull=True).exclude(
            departures__at__gte=recent
        )
        for mission in gone:
            mission.delete()
        self.stdout.write(f"Pruned {len(gone)} deleted missions.")
