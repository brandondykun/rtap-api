from django.core.management.base import BaseCommand

from missions.sharing import end_idle_missions


class Command(BaseCommand):
    help = (
        "Records the end of every running mission that went idle (no uploads or live"
        " connections for the site's idle_end_hours). Run daily. An idle mission already"
        " counts as not running; this only fills in when it ended."
    )

    def handle(self, *args, **options):
        ended = end_idle_missions()
        self.stdout.write(f"Ended {ended} idle missions.")
