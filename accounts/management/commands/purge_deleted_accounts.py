from django.core.management.base import BaseCommand

from accounts import lifecycle


class Command(BaseCommand):
    help = "Permanently delete accounts whose 30-day deletion window has passed."

    def handle(self, *args, **options):
        count = lifecycle.purge_due()
        self.stdout.write(f"Purged {count} accounts.")
