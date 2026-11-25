import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

# Shared tables mirror the device schema (map/src/lib/db/schema.ts): same table and column names.
# Ids are client-generated UUIDs (no default); created_at/updated_at are client milliseconds;
# created_by/updated_by hold a user's public_id, set by the server. field_times is server-only
# (per-field last-write times for conflict resolution) and left out of sync rules.


class Mission(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=256)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="owned_missions",
    )
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=9)
    created_at = models.BigIntegerField()
    updated_at = models.BigIntegerField()
    field_times = models.JSONField(default=dict)

    class Meta:
        db_table = "missions"

    def __str__(self):
        return self.name


class MapItem(models.Model):
    id = models.UUIDField(primary_key=True)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="items")
    kind = models.CharField(max_length=32)
    geometry = models.TextField()
    sidc = models.CharField(max_length=32, null=True, blank=True)  # noqa: DJ001 (device column is nullable)
    name = models.CharField(max_length=256, null=True, blank=True)  # noqa: DJ001 (device column is nullable)
    notes = models.TextField(null=True, blank=True)  # noqa: DJ001 (device column is nullable)
    style = models.TextField(null=True, blank=True)  # noqa: DJ001 (device column is nullable)
    elevation_m = models.FloatField(null=True, blank=True)
    threat_range_m = models.FloatField(null=True, blank=True)
    horizontal_range_m = models.FloatField(null=True, blank=True)
    vertical_range_ft = models.FloatField(null=True, blank=True)
    created_by = models.CharField(max_length=9)
    updated_by = models.CharField(max_length=9)
    created_at = models.BigIntegerField()
    updated_at = models.BigIntegerField()
    field_times = models.JSONField(default=dict)

    class Meta:
        db_table = "map_items"

    def __str__(self):
        return f"{self.kind} {self.pk}"


class Overlay(models.Model):
    id = models.UUIDField(primary_key=True)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="overlays")
    name = models.CharField(max_length=256)
    sort_order = models.IntegerField()
    created_by = models.CharField(max_length=9)
    created_at = models.BigIntegerField()
    updated_at = models.BigIntegerField()
    field_times = models.JSONField(default=dict)

    class Meta:
        db_table = "overlays"

    def __str__(self):
        return self.name


class MapItemOverlay(models.Model):
    id = models.UUIDField(primary_key=True)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE)
    map_item = models.ForeignKey(MapItem, on_delete=models.CASCADE)
    overlay = models.ForeignKey(Overlay, on_delete=models.CASCADE)
    created_at = models.BigIntegerField()
    field_times = models.JSONField(default=dict)

    class Meta:
        db_table = "map_item_overlays"
        constraints = [
            models.UniqueConstraint(fields=["map_item", "overlay"], name="unique_item_overlay")
        ]

    def __str__(self):
        return str(self.pk)


class MapItemOverlayAlias(models.Model):
    """Another device's id for an existing link: two members linked the same item and overlay
    offline, each under their own id. A DELETE or PATCH of the alias applies to the link, so
    removing the item from the overlay on either device works. Server-only (not synced)."""

    id = models.UUIDField(primary_key=True)
    link = models.ForeignKey(MapItemOverlay, on_delete=models.CASCADE, related_name="aliases")

    class Meta:
        db_table = "map_item_overlay_aliases"

    def __str__(self):
        return f"{self.pk} -> {self.link_id}"


class DeletedRow(models.Model):
    """The id of a shared row that was deleted for good, so a late upload can't recreate it.
    No FKs: the rows (and the mission) are gone. A fully deleted mission keeps only its own
    entry. Server-only (not synced)."""

    id = models.UUIDField(primary_key=True)
    table = models.CharField(max_length=32)
    mission_id = models.UUIDField(db_index=True)
    deleted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "missions_deleted_rows"

    def __str__(self):
        return f"{self.table} {self.pk}"


class MissionMember(models.Model):
    class State(models.TextChoices):
        ACTIVE = "active"
        DEPARTING = "departing"

    class Reason(models.TextChoices):
        REMOVED = "removed"
        MISSION_DELETED = "mission_deleted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mission_memberships"
    )
    joined_at = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    departure_reason = models.CharField(max_length=16, choices=Reason, blank=True)
    departed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "mission_members"
        constraints = [
            models.UniqueConstraint(fields=["mission", "user"], name="unique_mission_member")
        ]

    def __str__(self):
        return f"{self.user_id} in {self.mission_id}"


class MissionInvite(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="invites")
    invited_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mission_invites"
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "mission_invites"
        constraints = [
            models.UniqueConstraint(
                fields=["mission", "invited_user"], name="unique_mission_invite"
            )
        ]

    def __str__(self):
        return f"{self.invited_user_id} to {self.mission_id}"


class RefusedUpload(models.Model):
    """An upload the server refused; the raw body is kept so no user data is lost."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    received_at = models.DateTimeField(auto_now_add=True)
    body = models.TextField()
    code = models.CharField(max_length=64)
    index = models.IntegerField(null=True, blank=True)
    detail = models.TextField()
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "refused_uploads"

    def __str__(self):
        return f"{self.code} {self.pk}"


class SetAsideOperation(models.Model):
    """An operation the server did not apply (e.g. a departed mission); stored whole."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    received_at = models.DateTimeField(auto_now_add=True)
    batch_id = models.UUIDField()
    mission_id = models.UUIDField(null=True, blank=True)  # no FK: the mission may be gone
    operation = models.JSONField()
    reason = models.CharField(max_length=64)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "set_aside_operations"

    def __str__(self):
        return f"{self.reason} {self.pk}"


class MissionEvent(models.Model):
    """One change to a mission's shared data or membership, written in the same transaction.

    Append-only. `subject` and `action` are open text (known values in `missions.events`), so a
    new kind of shared thing needs no schema change. `id` always increases: a later alert sender
    processes "everything after id N"."""

    id = models.BigAutoField(primary_key=True)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="events")
    actor_public_id = models.CharField(max_length=9)
    actor_callsign = models.CharField(
        max_length=16,
        blank=True,
        default="",
        db_default="",
        help_text="The actor's callsign when the event was recorded.",
    )
    occurred_at = models.BigIntegerField(help_text="The edit time, ms.")
    received_at = models.DateTimeField(auto_now_add=True)
    subject = models.CharField(max_length=32)
    subject_id = models.CharField(max_length=64)
    action = models.CharField(max_length=32)
    fields = models.JSONField(default=list, help_text="The columns changed.")
    values = models.JSONField(default=dict, help_text="The new values of those columns.")
    target_public_id = models.CharField(max_length=9, blank=True)
    subject_name = models.CharField(max_length=520, blank=True)
    item_kind = models.CharField(max_length=32, blank=True)
    sidc = models.CharField(max_length=32, blank=True)

    class Meta:
        db_table = "mission_events"
        indexes = [models.Index(fields=["mission", "-id"], name="mission_events_mission_id_desc")]

    def __str__(self):
        return f"{self.subject} {self.action} {self.subject_id}"
