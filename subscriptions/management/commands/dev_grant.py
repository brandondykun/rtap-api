"""Local development only: give an account a test subscription or Op Pass from the command line.

python manage.py dev_grant me@example.com platoon            # on until turned off
python manage.py dev_grant me@example.com squad --minutes 2  # to try a lapse
python manage.py dev_grant me@example.com company --days 30
python manage.py dev_grant me@example.com squad --pass       # an unused Op Pass
python manage.py dev_grant me@example.com --off              # end the test grants now
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from missions.sharing import host_cover_changed
from subscriptions.models import Subscription
from subscriptions.views import active_dev_grants


class Command(BaseCommand):
    help = "Give an account a dev subscription or Op Pass on any tier (DJANGO_DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("plan", nargs="?", choices=Subscription.Plan.values)
        length = parser.add_mutually_exclusive_group()
        length.add_argument("--minutes", type=int, help="Ends after this many minutes.")
        length.add_argument("--days", type=int, help="Ends after this many days.")
        length.add_argument("--pass", dest="op_pass", action="store_true", help="An Op Pass.")
        length.add_argument("--off", action="store_true", help="End the dev grants now.")

    def handle(self, *args, email, plan, minutes, days, op_pass, off, **options):
        if not settings.DEBUG:
            raise CommandError("dev_grant only runs in local development (DJANGO_DEBUG on).")
        user = User.objects.filter(email__iexact=email).first()
        if user is None:
            raise CommandError(f"No account with the email {email}.")
        now = timezone.now()
        running = active_dev_grants(user, now)
        if off:
            count = running.update(expires_at=now)
            host_cover_changed(user.pk)
            self.stdout.write(f"Ended {count} dev subscription(s) for {user.email}.")
            return
        if plan is None:
            raise CommandError("Give a plan: " + ", ".join(Subscription.Plan.values) + ".")
        if op_pass:
            Subscription.objects.create(
                user=user,
                plan=plan,
                kind=Subscription.Kind.OP_PASS,
                source=Subscription.Source.DEV,
                starts_at=now,
                note="Test pass (dev_grant)",
            )
            self.stdout.write(f"Gave {user.email} an unused {plan} Op Pass.")
            return
        running.update(expires_at=now)
        if minutes is not None:
            expires_at = now + timedelta(minutes=minutes)
        elif days is not None:
            expires_at = now + timedelta(days=days)
        else:
            expires_at = None
        Subscription.objects.create(
            user=user,
            plan=plan,
            source=Subscription.Source.DEV,
            starts_at=now,
            expires_at=expires_at,
            note="Test grant (dev_grant)",
        )
        until = "until turned off" if expires_at is None else f"until {expires_at:%Y-%m-%d %H:%M}"
        self.stdout.write(f"Gave {user.email} a dev {plan} subscription {until}.")
