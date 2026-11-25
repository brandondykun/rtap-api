from django.core.management.base import BaseCommand

from core.site_settings import get_site_settings
from missions import events


class Command(BaseCommand):
    help = "Delete mission events older than the site's event retention limit."

    def handle(self, *args, **options):
        count = events.prune(get_site_settings().event_retention_days)
        self.stdout.write(f"Pruned {count} events.")
