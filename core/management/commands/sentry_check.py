"""Sends one message to Sentry, to check a deploy reports (run from App Platform's console)."""

import sentry_sdk
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Send a check event to Sentry."

    def handle(self, *args, **options):
        client = sentry_sdk.get_client()
        if not client.is_active():
            raise CommandError("Sentry is off: set SENTRY_DSN.")
        environment = client.options["environment"]
        sentry_sdk.capture_message(f"Sentry check from {environment}")
        sentry_sdk.flush(timeout=5)
        self.stdout.write(f"Sent a check event to Sentry ({environment}).")
