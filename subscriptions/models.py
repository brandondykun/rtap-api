import uuid

from django.conf import settings
from django.db import models


class Subscription(models.Model):
    """A period during which a user may sync and share missions: starts_at <= now < expires_at."""

    class Plan(models.TextChoices):
        TEAM = "team", "Team"

    class Source(models.TextChoices):
        ADMIN = "admin", "Admin"
        DEV = "dev", "Dev test grant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions"
    )
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.TEAM)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.ADMIN)
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)

    class Meta:
        db_table = "subscriptions"
        indexes = [models.Index(fields=["user", "expires_at"])]

    def __str__(self):
        return f"{self.plan} until {self.expires_at:%Y-%m-%d %H:%M}"
