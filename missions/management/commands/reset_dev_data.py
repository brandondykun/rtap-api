from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from missions.dev import delete_all_placeholders
from missions.models import DeletedRow, Mission, RefusedUpload, SetAsideOperation


class Command(BaseCommand):
    help = (
        "Local development only: deletes every mission and everything in them (items, overlays,"
        " members, invites, the change log), deleted-row ids, refused and set-aside uploads."
        " Placeholder players (dev seat filling) go too."
        " Accounts, subscriptions, legal documents and site settings stay. --accounts also deletes"
        " every account that isn't staff. Phones that sync receive the deletions."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--accounts", action="store_true", help="Also delete every account that isn't staff."
        )
        parser.add_argument("--yes", action="store_true", help="Don't ask first.")

    def handle(self, *args, accounts=False, yes=False, **options):
        if not settings.DEBUG:
            raise CommandError("reset_dev_data only runs in local development (DJANGO_DEBUG on).")
        what = "every mission" + (" and every account that isn't staff" if accounts else "")
        if not yes:
            answer = input(f"Delete {what} on this server? Synced phones lose them too. [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                self.stdout.write("Nothing deleted.")
                return
        with transaction.atomic():
            # Missions cascade to their items, overlays, links, members, invites and events.
            missions = Mission.objects.count()
            Mission.objects.all().delete()
            DeletedRow.objects.all().delete()
            RefusedUpload.objects.all().delete()
            SetAsideOperation.objects.all().delete()
            delete_all_placeholders()
            if accounts:
                people = User.objects.filter(is_staff=False)
                users = people.count()
                people.delete()
        done = f"Deleted {missions} missions" + (f" and {users} accounts" if accounts else "")
        self.stdout.write(f"{done}.")
