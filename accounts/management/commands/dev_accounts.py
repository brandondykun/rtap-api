import datetime
import json
from pathlib import Path

from django.conf import settings
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from accounts.models import Session, TermsAcceptance, User
from core.models import LegalDocument
from missions.dev import PLACEHOLDER_DOMAIN
from missions.models import Mission
from subscriptions.models import Subscription

DEFAULT_FILE = Path(settings.BASE_DIR) / ".dev-data" / "accounts.json"
USER_FIELDS = (
    "email",
    "password",
    "email_confirmed_at",
    "preferred_callsign",
    "first_name",
    "last_name",
    "rank",
    "public_id",
    "is_active",
    "is_staff",
    "is_superuser",
    "date_joined",
    "deletion_requested_at",
    "deletion_due_at",
    "last_login",
)


class _Encoder(DjangoJSONEncoder):
    """Times in full: DjangoJSONEncoder cuts them to milliseconds."""

    def default(self, o):
        if isinstance(o, datetime.datetime):
            return o.isoformat()
        return super().default(o)


def _doc(doc: LegalDocument) -> list[str]:
    return [doc.kind, doc.version.isoformat()]


class Command(BaseCommand):
    help = (
        "Local development only. 'save' writes every account (same ids, public IDs, passwords,"
        " callsigns, admin flags), its subscriptions, sign-in sessions and agreed Terms to a file;"
        " 'load' puts them back after the database is wiped. Accounts whose email is already here"
        " are skipped. The file holds emails and password hashes: it is git-ignored."
    )

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("save", "load"))
        parser.add_argument("--file", type=Path, default=DEFAULT_FILE)

    def handle(self, *args, action, file, **options):
        if not settings.DEBUG:
            raise CommandError("dev_accounts only runs in local development (DJANGO_DEBUG on).")
        if action == "save":
            self._save(file)
        else:
            self._load(file)

    def _save(self, file: Path):
        # Placeholder players (dev seat filling) are left out: reset_dev_data removes them.
        users = list(
            User.objects.exclude(email__endswith=f"@{PLACEHOLDER_DOMAIN}").order_by("date_joined")
        )
        data = {
            "users": serializers.serialize("python", users, fields=USER_FIELDS),
            "subscriptions": serializers.serialize(
                "python", Subscription.objects.filter(user__in=users)
            ),
            "sessions": serializers.serialize("python", Session.objects.filter(user__in=users)),
            # The Terms and Privacy rows get new ids when a fresh database seeds them: kept by
            # kind and version instead.
            "terms": [
                {
                    "user": str(t.user_id),
                    "terms": _doc(t.terms),
                    "privacy": _doc(t.privacy),
                    "accepted_at": t.accepted_at,
                }
                for t in TermsAcceptance.objects.filter(user__in=users).select_related(
                    "terms", "privacy"
                )
            ],
        }
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(data, cls=_Encoder, indent=2))
        self.stdout.write(f"Saved {len(users)} accounts to {file}.")

    def _load(self, file: Path):
        if not file.exists():
            raise CommandError(f"No saved accounts at {file}. Run 'dev_accounts save' first.")
        data = json.loads(file.read_text())
        existing = set(User.objects.values_list("email", flat=True))
        loaded, skipped = set(), []
        with transaction.atomic():
            for obj in serializers.deserialize("python", data["users"]):
                if obj.object.email in existing:
                    skipped.append(obj.object.email)
                    continue
                obj.save()
                loaded.add(str(obj.object.pk))
            for key in ("subscriptions", "sessions"):
                for obj in serializers.deserialize("python", data[key]):
                    if str(obj.object.user_id) not in loaded:
                        continue
                    mission_id = getattr(obj.object, "mission_id", None)
                    if mission_id and not Mission.objects.filter(pk=mission_id).exists():
                        # A used Op Pass whose mission went with the wipe: kept, unlinked.
                        obj.object.mission_id = None
                    obj.save()
            missing_docs = 0
            for t in data["terms"]:
                if t["user"] not in loaded:
                    continue
                terms = LegalDocument.objects.filter(kind=t["terms"][0], version=t["terms"][1])
                privacy = LegalDocument.objects.filter(
                    kind=t["privacy"][0], version=t["privacy"][1]
                )
                if not terms.exists() or not privacy.exists():
                    missing_docs += 1
                    continue
                TermsAcceptance.objects.create(
                    user_id=t["user"],
                    terms=terms.get(),
                    privacy=privacy.get(),
                    accepted_at=t["accepted_at"],
                )
        self.stdout.write(f"Loaded {len(loaded)} accounts from {file}.")
        if skipped:
            self.stdout.write(f"Skipped {len(skipped)} already here: {', '.join(skipped)}.")
        if missing_docs:
            self.stdout.write(
                f"Left out {missing_docs} Terms agreements whose version isn't in this database;"
                " those accounts are asked to agree again."
            )
