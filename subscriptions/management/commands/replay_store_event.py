"""Send a recorded RevenueCat event through the same code as the webhook.

python manage.py replay_store_event --list
python manage.py replay_store_event squad_purchase --user me@example.com
python manage.py replay_store_event upgrade_to_platoon --user me@example.com
python manage.py replay_store_event path/to/event.json --user me@example.com
python manage.py replay_store_event --resync --user me@example.com   # fetch from RevenueCat

A fixture's dates are moved so the event happens now, and the customer record comes from the
fixture instead of RevenueCat (local development only). Each fixture is the customer's whole
purchase state, so a replay replaces what earlier replays gave: op_pass_purchase after
squad_purchase leaves only the pass. Use dev_grant for a subscription alongside. --resync instead fetches the user's real
customer record and mirrors it: useful anywhere, e.g. after fixing a missing API key.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from subscriptions import store_fixtures
from subscriptions.models import STORE_SOURCES, Subscription
from subscriptions.revenuecat import RevenueCatError, fetch_subscriber
from subscriptions.store import process_event, sync_customer


class Command(BaseCommand):
    help = "Replay a recorded RevenueCat event for a user (DJANGO_DEBUG only), or --resync one."

    def add_arguments(self, parser):
        parser.add_argument("fixture", nargs="?", help="A fixture name (see --list) or a path.")
        parser.add_argument("--user", help="The account's email.")
        parser.add_argument("--list", action="store_true", help="List the fixtures.")
        parser.add_argument(
            "--resync", action="store_true", help="Mirror the user's real RevenueCat purchases."
        )

    def handle(self, *args, fixture, user, list, resync, **options):
        if list:
            for name in store_fixtures.names():
                self.stdout.write(name)
            return
        account = self._user(user)
        if resync:
            try:
                sync_customer(account, fetch_subscriber(account.public_id))
            except RevenueCatError as error:
                raise CommandError(str(error)) from error
            self._report(account)
            return
        if not settings.DEBUG:
            raise CommandError("Replaying fixtures only runs in local development (DJANGO_DEBUG).")
        if not fixture:
            raise CommandError("Give a fixture: " + ", ".join(store_fixtures.names()) + ".")
        try:
            webhook, subscriber = store_fixtures.load(fixture, user=account.public_id)
        except FileNotFoundError as error:
            raise CommandError(f"No fixture {fixture}. Try --list.") from error
        record = process_event(webhook, fetch=lambda _app_user_id: subscriber)
        self.stdout.write(f"Processed {record.type} for {account.email}.")
        self._report(account)

    def _user(self, email):
        if not email:
            raise CommandError("Give --user <email>.")
        account = User.objects.filter(email__iexact=email).first()
        if account is None:
            raise CommandError(f"No account with the email {email}.")
        return account

    def _report(self, account):
        rows = Subscription.objects.filter(user=account, source__in=STORE_SOURCES)
        for row in rows.order_by("created_at"):
            self.stdout.write(f"  {row.get_source_display()}: {row}")
        if not rows:
            self.stdout.write("  No store purchases.")
