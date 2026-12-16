from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from accounts.models import EmailCode, Session
from missions.models import RefusedUpload, SetAsideOperation
from subscriptions.models import StoreEvent

# How long each record is kept; the Privacy Policy states these, so change both together.
ENDED_SESSION_DAYS = 30  # after a sign-in ends (signed out, revoked, or unused past the limit)
EMAIL_CODE_DAYS = 1  # after a code expires
UPLOAD_DIAGNOSTIC_DAYS = 90  # refused uploads and set-aside operations (sync diagnostics)
STORE_EVENT_DAYS = 730  # RevenueCat webhook events, kept for refunds and accounting


class Command(BaseCommand):
    help = (
        "Delete records kept only for a while: ended sign-ins 30 days after they end, email codes a"
        " day after they expire, refused uploads and set-aside operations after 90 days, and"
        " RevenueCat events after two years."
    )

    def handle(self, *args, **options):
        now = timezone.now()
        idle_limit = timedelta(days=settings.AUTH_REFRESH_INACTIVITY_DAYS + ENDED_SESSION_DAYS)
        sessions, _ = Session.objects.filter(
            Q(revoked_at__lt=now - timedelta(days=ENDED_SESSION_DAYS))
            | Q(revoked_at__isnull=True, last_refreshed_at__lt=now - idle_limit)
        ).delete()
        self.stdout.write(f"Pruned {sessions} ended sign-ins.")

        codes, _ = EmailCode.objects.filter(
            expires_at__lt=now - timedelta(days=EMAIL_CODE_DAYS)
        ).delete()
        self.stdout.write(f"Pruned {codes} email codes.")

        upload_cutoff = now - timedelta(days=UPLOAD_DIAGNOSTIC_DAYS)
        refused, _ = RefusedUpload.objects.filter(received_at__lt=upload_cutoff).delete()
        aside, _ = SetAsideOperation.objects.filter(received_at__lt=upload_cutoff).delete()
        self.stdout.write(f"Pruned {refused} refused uploads and {aside} set-aside operations.")

        events, _ = StoreEvent.objects.filter(
            received_at__lt=now - timedelta(days=STORE_EVENT_DAYS)
        ).delete()
        self.stdout.write(f"Pruned {events} store events.")
