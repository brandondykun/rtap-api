import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone

from .identity import generate_public_id
from .managers import UserManager


class RetiredPublicId(models.Model):
    """Public ids of deleted accounts. Never handed out again."""

    public_id = models.CharField(max_length=9, unique=True)
    retired_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.public_id


class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    email_confirmed_at = models.DateTimeField(null=True, blank=True)
    preferred_callsign = models.CharField(max_length=16, blank=True)
    first_name = models.CharField(max_length=40, blank=True, db_default="")
    last_name = models.CharField(max_length=40, blank=True, db_default="")
    rank = models.CharField(max_length=24, blank=True, db_default="")
    public_id = models.CharField(max_length=9, unique=True, editable=False)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    deletion_requested_at = models.DateTimeField(null=True, blank=True)
    deletion_due_at = models.DateTimeField(null=True, blank=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        ordering = ["-date_joined"]

    def __str__(self):
        return self.email

    @property
    def email_confirmed(self) -> bool:
        return self.email_confirmed_at is not None

    @property
    def pending_deletion(self) -> bool:
        return self.deletion_requested_at is not None

    def clean(self):
        super().clean()
        self.email = self.email.strip().lower()

    def save(self, *args, **kwargs):
        if not self.public_id:
            self.public_id = self._new_public_id()
        super().save(*args, **kwargs)

    @staticmethod
    def _new_public_id() -> str:
        while True:
            candidate = generate_public_id()
            if (
                not User.objects.filter(public_id=candidate).exists()
                and not RetiredPublicId.objects.filter(public_id=candidate).exists()
            ):
                return candidate


class EmailCode(models.Model):
    """A short-lived 6-digit code emailed to a user. Only a keyed hash is stored."""

    class Purpose(models.TextChoices):
        CONFIRM_EMAIL = "confirm_email"
        RESET_PASSWORD = "reset_password"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="email_codes")
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "purpose", "-created_at"])]

    def __str__(self):
        return f"{self.purpose} for {self.user_id}"


class Session(models.Model):
    """One sign-in on one device. Refresh tokens carry its id and rotation generation."""

    class RevokeReason(models.TextChoices):
        SIGN_OUT = "sign_out"
        PASSWORD_RESET = "password_reset"
        PASSWORD_CHANGE = "password_change"
        ADMIN = "admin"
        REUSE_DETECTED = "reuse_detected"
        DELETION = "deletion"
        DEACTIVATED = "deactivated"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")
    device_label = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_refreshed_at = models.DateTimeField(default=timezone.now)
    generation = models.PositiveIntegerField(default=0)
    rotated_at = models.DateTimeField(null=True, blank=True)
    # A late retry of the previous key (after a lost reply) was let through since the device last
    # refreshed with its newest key; one more would be reuse.
    late_retry_used = models.BooleanField(default=False)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=20, choices=RevokeReason.choices, blank=True)

    class Meta:
        ordering = ["-last_refreshed_at"]

    def __str__(self):
        return f"{self.device_label or 'session'} for {self.user_id}"

    @property
    def is_live(self) -> bool:
        """Not revoked and refreshed within the inactivity window."""
        if self.revoked_at is not None:
            return False
        idle = timezone.now() - self.last_refreshed_at
        return idle <= timedelta(days=settings.AUTH_REFRESH_INACTIVITY_DAYS)


class TermsAcceptance(models.Model):
    """The Terms and Privacy Policy versions a user agreed to, and when. A re-agreement adds a
    row. The versions can't be deleted while a row points at them."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="terms_acceptances")
    terms = models.ForeignKey(
        "core.LegalDocument",
        on_delete=models.PROTECT,
        related_name="+",
        limit_choices_to={"kind": "terms"},
    )
    privacy = models.ForeignKey(
        "core.LegalDocument",
        on_delete=models.PROTECT,
        related_name="+",
        limit_choices_to={"kind": "privacy"},
    )
    accepted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-accepted_at"]

    def __str__(self):
        return (
            f"{self.user_id} agreed to terms {self.terms.version}, privacy {self.privacy.version}"
        )
