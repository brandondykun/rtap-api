from django.core.management.base import BaseCommand

from core.site_settings import get_site_settings
from missions import deleted_rows


class Command(BaseCommand):
    help = "Delete deleted-row ids older than the site's retention limit."

    def handle(self, *args, **options):
        count = deleted_rows.prune(get_site_settings().deleted_ids_retention_days)
        self.stdout.write(f"Pruned {count} deleted ids.")
