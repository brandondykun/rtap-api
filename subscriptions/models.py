import uuid

from django.conf import settings
from django.db import models


class Subscription(models.Model):
    """A user's entitlement to share missions.

    A subscription (kind "subscription") covers starts_at <= now < expires_at, or for good when
    expires_at is empty (a lifetime free grant). An Op Pass (kind "op_pass") is bought once and
    covers a single mission: the first time that mission is started the pass is bound to it
    (`mission`) and its clock starts (starts_at, expires_at). Until then it has no expiry.
    """

    class Plan(models.TextChoices):
        """The tier: how many players a mission may have (the seats are in SiteSettings)."""

        SQUAD = "squad", "Squad"
        PLATOON = "platoon", "Platoon"
        COMPANY = "company", "Company"
        BATTALION = "battalion", "Battalion"

    class Kind(models.TextChoices):
        SUBSCRIPTION = "subscription", "Subscription"
        OP_PASS = "op_pass", "Op Pass"

    class Source(models.TextChoices):
        ADMIN = "admin", "Free grant (admin)"
        DEV = "dev", "Dev test grant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions"
    )
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.SQUAD)
    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        default=Kind.SUBSCRIPTION,
        # The pre-deploy migration runs while the old code, which doesn't know the column, serves.
        db_default=Kind.SUBSCRIPTION,
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.ADMIN)
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField(
        null=True, blank=True, help_text="Empty: never ends (a lifetime grant, or an unused pass)."
    )
    mission = models.ForeignKey(
        "missions.Mission",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="op_passes",
        help_text="Op Pass only: the mission it was used on. Set once, when the mission starts.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)

    class Meta:
        db_table = "subscriptions"
        indexes = [models.Index(fields=["user", "expires_at"])]

    def __str__(self):
        name = f"{self.get_plan_display()} {self.get_kind_display()}"
        if self.expires_at is None:
            return f"{name}, no end"
        return f"{name} until {self.expires_at:%Y-%m-%d %H:%M}"
