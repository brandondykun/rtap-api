from django.core.management.base import BaseCommand

from missions.cover import sweep_uncovered


class Command(BaseCommand):
    help = (
        "Marks missions nobody pays for (uncovered_since) and takes off the server those still"
        " uncovered after the site's uncovered_grace_days; every member's device then copies"
        " them. Clears the mark when cover is back. Run daily."
    )

    def handle(self, *args, **options):
        removed = sweep_uncovered()
        self.stdout.write(f"Took {removed} uncovered missions off the server.")
