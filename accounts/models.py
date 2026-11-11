import uuid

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
