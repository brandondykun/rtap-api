import re
import uuid

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

SITE_SETTINGS_CACHE_KEY = "site_settings"
# The current (Terms, Privacy) pair, cached by accounts.terms.current_versions.
LEGAL_CACHE_KEY = "legal:current"

DEFAULT_MAX_UPLOAD_OPERATIONS = 10_000
DEFAULT_MAX_UPLOAD_BYTES = 10_485_760
MIN_MISSION_SEATS = 2
DEFAULT_DELETED_IDS_RETENTION_DAYS = 365
MIN_DELETED_IDS_RETENTION_DAYS = 180
DEFAULT_EVENT_RETENTION_DAYS = 30
# Players per mission, the host included, on each tier (Subscription.Plan), smallest first.
DEFAULT_TIER_SEATS = {"squad": 9, "platoon": 30, "company": 120, "battalion": 300}
MIN_EVENT_RETENTION_DAYS = 7
DEFAULT_IDLE_END_HOURS = 24
DEFAULT_OP_PASS_HOURS = 72
DEFAULT_MAX_HOSTED_MISSIONS = 100
DEFAULT_UNCOVERED_GRACE_DAYS = 30
# PowerSync Cloud Pro includes 1,000 peak concurrent clients: warn a while before.
DEFAULT_SCALING_CHECK_DEVICES = 800

# The rate strings DRF's SimpleRateThrottle parses: "<count>/<period>" (it reads the first letter).
RATE_PATTERN = re.compile(r"^[1-9]\d*/(s|sec|second|m|min|minute|h|hour|d|day)$")


def validate_rate(value: str) -> None:
    if not RATE_PATTERN.match(value):
        raise ValidationError(
            "Use a rate like 10/min: a whole number, a slash, then second, minute, hour or day.",
            code="invalid_rate",
        )


def rate_field(default: str) -> models.CharField:
    return models.CharField(max_length=16, default=default, validators=[validate_rate])


class SiteSettings(models.Model):
    """The one row of limits and throttle rates the admin can change without a restart.

    Read it through core.site_settings.get_site_settings(), never directly."""

    sharing_enabled = models.BooleanField(
        default=True,
        help_text="Off: invites can't be sent or accepted. Uploads still work.",
    )
    max_mission_seats = models.PositiveIntegerField(
        default=50, help_text="No longer used: seats come from the host's tier (below)."
    )
    # The pre-deploy migration runs while the old code, which doesn't know the columns, serves.
    squad_seats = models.PositiveIntegerField(
        default=DEFAULT_TIER_SEATS["squad"],
        db_default=DEFAULT_TIER_SEATS["squad"],
        help_text="Players per mission on Squad, the host included.",
    )
    platoon_seats = models.PositiveIntegerField(
        default=DEFAULT_TIER_SEATS["platoon"],
        db_default=DEFAULT_TIER_SEATS["platoon"],
        help_text="Players per mission on Platoon, the host included.",
    )
    company_seats = models.PositiveIntegerField(
        default=DEFAULT_TIER_SEATS["company"],
        db_default=DEFAULT_TIER_SEATS["company"],
        help_text="Players per mission on Company, the host included.",
    )
    battalion_seats = models.PositiveIntegerField(
        default=DEFAULT_TIER_SEATS["battalion"],
        db_default=DEFAULT_TIER_SEATS["battalion"],
        help_text="Players per mission on Battalion, the host included.",
    )
    idle_end_hours = models.PositiveIntegerField(
        default=DEFAULT_IDLE_END_HOURS,
        db_default=DEFAULT_IDLE_END_HOURS,
        help_text="A running mission ends after this many hours with no uploads or live "
        "connections. At least 1.",
    )
    op_pass_hours = models.PositiveIntegerField(
        default=DEFAULT_OP_PASS_HOURS,
        db_default=DEFAULT_OP_PASS_HOURS,
        help_text="How long an Op Pass lasts from its mission's first start. At least 1.",
    )
    max_hosted_missions = models.PositiveIntegerField(
        default=DEFAULT_MAX_HOSTED_MISSIONS,
        db_default=DEFAULT_MAX_HOSTED_MISSIONS,
        help_text="Missions one host can keep on the server, running or stopped. At the limit, "
        "a new one stays on the host's device until they delete one. At least 1.",
    )
    uncovered_grace_days = models.PositiveIntegerField(
        default=DEFAULT_UNCOVERED_GRACE_DAYS,
        db_default=DEFAULT_UNCOVERED_GRACE_DAYS,
        help_text="Days any mission kept on the server with nothing paying for it stays there, "
        "counted from when the daily sweep stamps it, before it is removed. At least 1.",
    )
    scaling_check_devices = models.PositiveIntegerField(
        default=DEFAULT_SCALING_CHECK_DEVICES,
        db_default=DEFAULT_SCALING_CHECK_DEVICES,
        help_text="When the dashboard's Devices online now reaches this, it warns. Each device "
        "with the app open is one PowerSync Cloud client: Pro includes 1,000 at the busiest "
        "moment each month ($30 per 1,000 more, 3,000 at most), the Free plan 50. 0 turns the "
        "warning off.",
    )
    max_upload_operations = models.PositiveIntegerField(
        default=DEFAULT_MAX_UPLOAD_OPERATIONS,
        help_text="Operations per upload. Can only be raised above the default.",
    )
    max_upload_bytes = models.PositiveIntegerField(
        default=DEFAULT_MAX_UPLOAD_BYTES,
        help_text="Bytes per upload. Can only be raised above the default.",
    )
    deleted_ids_retention_days = models.PositiveIntegerField(
        default=DEFAULT_DELETED_IDS_RETENTION_DAYS,
        # The pre-deploy migration runs while the old code, which doesn't know the column, serves.
        db_default=DEFAULT_DELETED_IDS_RETENTION_DAYS,
        help_text="Days a deleted row's id is kept so a late upload can't bring the row back. "
        "At least 180.",
    )
    event_retention_days = models.PositiveIntegerField(
        default=DEFAULT_EVENT_RETENTION_DAYS,
        # The pre-deploy migration runs while the old code, which doesn't know the column, serves.
        db_default=DEFAULT_EVENT_RETENTION_DAYS,
        help_text="Days a mission's activity events are kept. At least 7.",
    )
    rate_mission_invite = rate_field("30/hour")
    rate_mission_join_request = models.CharField(
        max_length=16,
        default="30/hour",
        # The pre-deploy migration runs while the old code, which doesn't know the column, serves.
        db_default="30/hour",
        validators=[validate_rate],
    )
    rate_sync_upload = rate_field("600/min")
    rate_user_lookup = rate_field("30/min")
    rate_purchase_refresh = rate_field("60/hour")
    rate_auth_login = rate_field("10/min")
    rate_auth_register = rate_field("10/hour")
    rate_auth_code = rate_field("10/min")
    rate_auth_refresh = rate_field("60/min")

    class Meta:
        verbose_name = "site settings"
        verbose_name_plural = "site settings"

    def __str__(self):
        return "Site settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete(SITE_SETTINGS_CACHE_KEY)

    def clean(self):
        errors = {}
        if self.max_mission_seats < MIN_MISSION_SEATS:
            errors["max_mission_seats"] = f"At least {MIN_MISSION_SEATS}."
        tiers = list(DEFAULT_TIER_SEATS)
        for smaller, larger in zip(tiers, tiers[1:], strict=False):
            if getattr(self, f"{larger}_seats") <= getattr(self, f"{smaller}_seats"):
                errors[f"{larger}_seats"] = f"More than {smaller.title()}."
        if self.squad_seats < MIN_MISSION_SEATS:
            errors["squad_seats"] = f"At least {MIN_MISSION_SEATS}."
        for field in (
            "idle_end_hours",
            "op_pass_hours",
            "max_hosted_missions",
            "uncovered_grace_days",
        ):
            if getattr(self, field) < 1:
                errors[field] = "At least 1."
        if self.max_upload_operations < DEFAULT_MAX_UPLOAD_OPERATIONS:
            errors["max_upload_operations"] = f"At least {DEFAULT_MAX_UPLOAD_OPERATIONS:,}."
        if self.max_upload_bytes < DEFAULT_MAX_UPLOAD_BYTES:
            errors["max_upload_bytes"] = f"At least {DEFAULT_MAX_UPLOAD_BYTES:,}."
        if self.deleted_ids_retention_days < MIN_DELETED_IDS_RETENTION_DAYS:
            errors["deleted_ids_retention_days"] = f"At least {MIN_DELETED_IDS_RETENTION_DAYS}."
        if self.event_retention_days < MIN_EVENT_RETENTION_DAYS:
            errors["event_retention_days"] = f"At least {MIN_EVENT_RETENTION_DAYS}."
        if errors:
            raise ValidationError(errors)


class LegalDocumentManager(models.Manager):
    def current(self, kind: str) -> "LegalDocument | None":
        """The published row of this kind with the greatest version, or None."""
        return self.filter(kind=kind, published_at__isnull=False).order_by("-version").first()


class LegalDocument(models.Model):
    """One version of the Terms or the Privacy Policy. A draft is editable; once published it
    never changes and can't be deleted, so what a person agreed to can always be shown."""

    class Kind(models.TextChoices):
        TERMS = "terms", "Terms"
        PRIVACY = "privacy", "Privacy Policy"

    # What a published row may not change.
    FROZEN_FIELDS = ("kind", "version", "title", "body", "published_at")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    version = models.DateField(help_text="The date shown as 'Updated <date>'.")
    title = models.CharField(max_length=120)
    body = models.TextField(help_text="Markdown.")
    published_at = models.DateTimeField(
        null=True, blank=True, help_text="Empty while a draft. Set by Publish."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = LegalDocumentManager()

    class Meta:
        ordering = ["kind", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "version"], name="legal_unique_kind_version")
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.version}"

    def save(self, *args, **kwargs):
        stored = self._stored()
        if stored is not None and stored.is_published:
            changed = [f for f in self.FROZEN_FIELDS if getattr(self, f) != getattr(stored, f)]
            if changed:
                raise ValidationError(
                    f"A published version can't be changed ({', '.join(changed)}). "
                    "Publish a new version instead.",
                    code="published_immutable",
                )
        super().save(*args, **kwargs)
        self._clear_current_cache()

    def delete(self, *args, **kwargs):
        stored = self._stored()
        if self.is_published or (stored is not None and stored.is_published):
            raise ValidationError(
                "A published version can't be deleted.", code="published_immutable"
            )
        result = super().delete(*args, **kwargs)
        self._clear_current_cache()
        return result

    @staticmethod
    def _clear_current_cache() -> None:
        # Once committed: cleared earlier, a request in between could cache the old pair again.
        transaction.on_commit(lambda: cache.delete(LEGAL_CACHE_KEY))

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    def _stored(self) -> "LegalDocument | None":
        if self._state.adding:
            return None
        return LegalDocument.objects.filter(pk=self.pk).first()

    def publish(self) -> None:
        """Make this draft the current version. Its version must be later than the current one."""
        if self.is_published:
            raise ValidationError("This version is already published.", code="already_published")
        current = LegalDocument.objects.current(self.kind)
        if current is not None and self.version <= current.version:
            raise ValidationError(
                f"The version must be later than the current one ({current.version}).",
                code="version_not_later",
            )
        self.published_at = timezone.now()
        try:
            self.save()
        except Exception:
            self.published_at = None
            raise
