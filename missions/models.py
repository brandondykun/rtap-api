import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from .identity import shown_callsign, shown_rank

# Shared tables mirror the device schema (map/src/lib/db/schema.ts): same table and column names.
# Ids are client-generated UUIDs (no default); created_at/updated_at are client milliseconds;
# created_by/updated_by hold a user's public_id, set by the server. field_times is server-only
# (per-field last-write times for conflict resolution) and left out of sync rules.


# A mission's join code: short enough to read out or type (shown as K7MQ-4XRT), from letters
# and digits that can't be mistaken for each other (no 0/O, 1/I/L, U). 30^8 codes; requests
# are rate limited and still need approving.
JOIN_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
JOIN_CODE_LENGTH = 8


def new_join_code() -> str:
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(JOIN_CODE_LENGTH))


def normalize_join_code(text: str) -> str:
    """A code as typed or scanned, as stored: any case, with or without its dash and spaces."""
    return "".join(c for c in text.upper() if c.isalnum())


class Mission(models.Model):
    id = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=256)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="owned_missions",
    )
    owner_public_id = models.CharField(max_length=9, blank=True)
    members_can_invite = models.BooleanField(default=False)
    join_code = models.CharField(max_length=32, unique=True, default=new_join_code)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Sharing (missions.sharing): when the host last started and ended it, and when the run stops
    # on its own (`runs_until`: idle, or the host's cover ending). Synced, so phones tell whether
    # it runs without asking (subscriptions.entitlements.sharing_state reads the same fields).
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    runs_until = models.DateTimeField(null=True, blank=True)
    # On the server only to sync its owner's devices; never shared yet (cleared by start).
    sync_only = models.BooleanField(default=True, db_default=True)
    # Since when its owner's cover no longer holds it on the server (personal cloud sync).
    uncovered_since = models.DateTimeField(null=True, blank=True)
    # Its seats, synced so every phone shows "members / seats" without asking: the host's
    # subscription tier's (empty without one), and the Op Pass's on it until `pass_until`. The
    # seats now are the larger of the two that still apply (entitlements.mission_seats). Written
    # with `runs_until` (sharing.refresh_cover).
    plan_seats = models.PositiveIntegerField(null=True, blank=True)
    pass_seats = models.PositiveIntegerField(null=True, blank=True)
    pass_until = models.DateTimeField(null=True, blank=True)
    # When the owner last stopped everyone's location sharing (sharing.stop_locations). Synced: a
    # phone shares again only once it acknowledges this time (live.access.stop_acknowledged).
    location_stopped_at = models.DateTimeField(null=True, blank=True)
    # Its last upload or live connection, written at most hourly (server-only).
    last_activity_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=9)
    created_at = models.BigIntegerField()
    updated_at = models.BigIntegerField()
    field_times = models.JSONField(default=dict)

    class Meta:
        db_table = "missions"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.owner_public_id and self.owner_id is not None:
            self.owner_public_id = self.owner.public_id
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "owner_public_id"}
        super().save(*args, **kwargs)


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
        NOT_COVERED = "not_covered"
        KEPT_ON_DEVICE = "kept_on_device"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mission_memberships"
    )
    joined_at = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    departure_reason = models.CharField(max_length=16, choices=Reason, blank=True)
    departed_at = models.DateTimeField(null=True, blank=True)
    # Names this departure; its copy's id derives from it. Set when the row turns departing,
    # cleared on rejoin. Synced, so every phone of the account builds the same copy.
    departure_token = models.UUIDField(null=True, blank=True)
    # Copied from the user and the mission so devices can sync who is on a team.
    public_id = models.CharField(max_length=9, blank=True)
    callsign = models.CharField(max_length=16, blank=True)
    first_name = models.CharField(max_length=40, blank=True, db_default="")
    last_name = models.CharField(max_length=40, blank=True, db_default="")
    rank = models.CharField(max_length=24, blank=True, db_default="")
    is_owner = models.BooleanField(default=False)
    # What this member uses in this mission; blank means the account's. callsign and rank above
    # hold what is shown (see missions.identity).
    mission_callsign = models.CharField(max_length=16, blank=True, default="", db_default="")
    mission_rank = models.CharField(max_length=24, blank=True, default="", db_default="")
    callsign_note = models.CharField(max_length=16, blank=True, default="", db_default="")
    # Their role in this mission: a 2525D dismounted individual entity (6 digits), '' for
    # Unspecified, and whether they carry the leader mark. Set only by the member.
    mission_role = models.CharField(max_length=6, blank=True, default="", db_default="")
    mission_leader = models.BooleanField(default=False, db_default=False)
    # When the note was last set (null without one): a phone tells a note set while it had the
    # mission from one set before it, and only tells the person about the first kind.
    callsign_note_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "mission_members"
        constraints = [
            models.UniqueConstraint(fields=["mission", "user"], name="unique_mission_member")
        ]

    def __str__(self):
        return f"{self.user_id} in {self.mission_id}"

    def save(self, *args, **kwargs):
        self.public_id = self.user.public_id
        self.callsign = shown_callsign(self)
        self.first_name = self.user.first_name
        self.last_name = self.user.last_name
        self.rank = shown_rank(self)
        self.is_owner = self.mission.owner_id is not None and self.mission.owner_id == self.user_id
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = {
                *kwargs["update_fields"],
                "public_id",
                "callsign",
                "first_name",
                "last_name",
                "rank",
                "is_owner",
            }
        super().save(*args, **kwargs)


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


class MissionJoinRequest(models.Model):
    class State(models.TextChoices):
        PENDING = "pending"
        DECLINED = "declined"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="join_requests")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mission_join_requests"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "mission_join_requests"
        constraints = [
            models.UniqueConstraint(fields=["mission", "user"], name="unique_mission_join_request")
        ]

    def __str__(self):
        return f"{self.user_id} requests {self.mission_id}"


class Inbox(models.Model):
    """When something about a user's invites or join requests last changed (`missions/inbox.py`):
    synced to that user only, so their devices fetch the lists again instead of polling."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        primary_key=True,
        db_column="id",
        on_delete=models.CASCADE,
        related_name="inbox",
    )
    changed_at = models.DateTimeField()

    class Meta:
        db_table = "user_inboxes"
        verbose_name_plural = "inboxes"

    def __str__(self):
        return f"inbox of {self.user_id}"


class MissionDeparture(models.Model):
    """A membership that ended; kept so the user's phones can keep a copy and show a notice."""

    class Reason(models.TextChoices):
        REMOVED = "removed"
        MISSION_DELETED = "mission_deleted"
        LEFT = "left"
        FORCE_REMOVED = "force_removed"
        NOT_COVERED = "not_covered"
        KEPT_ON_DEVICE = "kept_on_device"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mission = models.ForeignKey(Mission, on_delete=models.CASCADE, related_name="departures")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mission_departures"
    )
    reason = models.CharField(max_length=16, choices=Reason)
    at = models.DateTimeField(default=timezone.now)
    token = models.UUIDField(
        default=uuid.uuid4, help_text="Names this departure (fresh each time)."
    )
    keep_copy = models.BooleanField(
        default=True, help_text="For a leave: whether the user chose to keep a copy."
    )

    class Meta:
        db_table = "mission_departures"
        constraints = [
            models.UniqueConstraint(fields=["mission", "user"], name="unique_mission_departure")
        ]

    def __str__(self):
        return f"{self.user_id} left {self.mission_id}"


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
