import re

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models

SITE_SETTINGS_CACHE_KEY = "site_settings"

DEFAULT_MAX_UPLOAD_OPERATIONS = 10_000
DEFAULT_MAX_UPLOAD_BYTES = 10_485_760
MIN_MISSION_SEATS = 2
DEFAULT_DELETED_IDS_RETENTION_DAYS = 365
MIN_DELETED_IDS_RETENTION_DAYS = 180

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
        default=50, help_text="Members plus pending invites per mission. At least 2."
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
    rate_mission_invite = rate_field("30/hour")
    rate_sync_upload = rate_field("600/min")
    rate_user_lookup = rate_field("30/min")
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
        if self.max_upload_operations < DEFAULT_MAX_UPLOAD_OPERATIONS:
            errors["max_upload_operations"] = f"At least {DEFAULT_MAX_UPLOAD_OPERATIONS:,}."
        if self.max_upload_bytes < DEFAULT_MAX_UPLOAD_BYTES:
            errors["max_upload_bytes"] = f"At least {DEFAULT_MAX_UPLOAD_BYTES:,}."
        if self.deleted_ids_retention_days < MIN_DELETED_IDS_RETENTION_DAYS:
            errors["deleted_ids_retention_days"] = f"At least {MIN_DELETED_IDS_RETENTION_DAYS}."
        if errors:
            raise ValidationError(errors)
