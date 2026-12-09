"""Send the real emails, filled with sample values, to one address: checks the mail settings work
and shows how the emails look in a real inbox.

    python manage.py send_test_email you@example.com                         # all of them
    python manage.py send_test_email you@example.com --email confirm_email   # just one
    python manage.py send_test_email you@example.com --smtp   # really send, even in development

Without --smtp it uses the app's mail backend (the console one in development). --smtp always sends
through Resend's SMTP server with EMAIL_HOST_PASSWORD (locally from api/.env). Unlike the app's own
sends, a failure is shown here instead of only logged.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from accounts import emails
from accounts.email_preview import samples
from accounts.models import User


class Command(BaseCommand):
    help = "Send the emails with sample values to one address, to check sending and the look."

    def add_arguments(self, parser):
        parser.add_argument("to", help="The address to send to.")
        parser.add_argument(
            "--email",
            choices=sorted(emails.SUBJECTS),
            help="Send only this one (default: all of them).",
        )
        parser.add_argument(
            "--smtp",
            action="store_true",
            help="Send through Resend's SMTP server even when the app's backend is the console.",
        )

    def handle(self, *args, to, email, smtp, **options):
        try:
            validate_email(to)
        except ValidationError:
            raise CommandError(f"{to!r} isn't an email address.") from None
        names = [email] if email else list(emails.SUBJECTS)
        values = samples()
        mailer = "smtp" if smtp else "default"
        backend = settings.MAILERS[mailer]["BACKEND"]
        if smtp and not settings.MAILERS["smtp"]["OPTIONS"].get("password"):
            raise CommandError(
                "EMAIL_HOST_PASSWORD isn't set. Put the Resend API key in it (locally: "
                "EMAIL_HOST_PASSWORD=re_... in api/.env, then docker compose up -d)."
            )
        self.stdout.write(f"From {settings.DEFAULT_FROM_EMAIL} via {backend}")
        for name in names:
            message = emails.build(name, to, {"user": User(email=to), **values[name]})
            try:
                message.send(using=mailer)
            except Exception as exc:
                raise CommandError(
                    f"Sending {name!r} failed: {exc}. Check EMAIL_HOST_PASSWORD (the Resend API "
                    "key) and that DEFAULT_FROM_EMAIL is on a domain verified in Resend."
                ) from exc
            self.stdout.write(self.style.SUCCESS(f"Sent {name}: {emails.SUBJECTS[name]}"))
        if backend.endswith("console.EmailBackend"):
            self.stdout.write(
                "That was the console backend: nothing left this machine. Add --smtp to really "
                "send (needs EMAIL_HOST_PASSWORD, the Resend API key)."
            )
