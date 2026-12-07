"""Applying an upload batch: one local transaction from a device, all or nothing.

Every operation is checked against the membership rules. A refused operation raises a 422
`ApiError` with `data={"index": i}`, which rolls the whole batch back; the view then stores the
raw body (`store_refusal`) so nothing the device sent is lost. Operations that can't apply for a
reason the device can show (another member got there first, the mission isn't running or nothing
pays for it, ...) are set aside (stored, with that reason) and the rest of the batch applies.

Each table has a `TableHandler` in `HANDLERS`.
"""

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.db import IntegrityError, models, transaction

from accounts.models import User
from core.exceptions import ApiError
from subscriptions.entitlements import at_mission_limit, can_share_new_mission, edit_counts

from . import deleted_rows, events
from .access import is_owner
from .field_times import apply_fields, create_time, edit_time
from .lifecycle import delete_mission
from .models import (
    MapItem,
    MapItemOverlay,
    MapItemOverlayAlias,
    Mission,
    MissionDeparture,
    MissionMember,
    Overlay,
    RefusedUpload,
    SetAsideOperation,
)
from .sharing import note_activity
from .upload_serializers import (
    LINKED_ROW_DELETED,
    MISSION_DELETED,
    MISSION_LIMIT,
    MISSION_NOT_RUNNING,
    NO_ENTITLEMENT,
    NOT_COVERED,
    ROW_DELETED,
    MapItemDataSerializer,
    MapItemOverlayDataSerializer,
    MissionDataSerializer,
    OperationEnvelopeSerializer,
    OverlayDataSerializer,
)

# The mission columns only its owner may change (a member's PATCH may only touch updated_at).
# Unknown keys (newer app versions) are ignored, so they never make a PATCH owner-only.
OWNER_ONLY_MISSION_COLUMNS = frozenset(MissionDataSerializer().fields) - {"updated_at"}


@dataclass
class SetAside:
    index: int
    reason: str


@dataclass
class UploadResult:
    set_aside: list[SetAside]


@dataclass
class Operation:
    index: int
    op: str
    type: str
    id: uuid.UUID
    data: dict


@dataclass
class Context:
    user: User
    now_ms: int
    batch_id: uuid.UUID
    operations: list
    set_aside: list[SetAside] = field(default_factory=list)
    # Missions this batch changed (each logged write): kept from going idle (missions.sharing).
    touched: set = field(default_factory=set)
    # Missions the owner deletes in this batch while others still need to copy them: the
    # batch's deletes of their children are ignored.
    kept_missions: set[uuid.UUID] = field(default_factory=set)

    def set_aside_operation(self, index: int, reason: str, mission_id) -> None:
        SetAsideOperation.objects.create(
            user=self.user,
            batch_id=self.batch_id,
            mission_id=mission_id,
            operation=self.operations[index],
            reason=reason,
        )
        self.set_aside.append(SetAside(index=index, reason=reason))


def set_aside_if_not_running(ctx: Context, index: int, mission: Mission, at_ms: int) -> bool:
    """Set aside an edit that doesn't count (`edit_counts`). The owner's: when nothing covers the
    mission (`not_covered`). A member's: when the mission isn't running, unless it was made
    (`at_ms`, client milliseconds) during its latest run (`mission_not_running`). True when it
    was set aside."""
    at = datetime.fromtimestamp(at_ms / 1000, tz=UTC)
    owner = is_owner(ctx.user, mission)
    if edit_counts(mission, at, owner=owner):
        return False
    ctx.set_aside_operation(index, NOT_COVERED if owner else MISSION_NOT_RUNNING, mission.pk)
    return True


def set_aside_if_cannot_share(ctx: Context, index: int, mission_id) -> bool:
    """Set aside an operation on a mission the server has never had (not here, never deleted)
    when the user can't put a new one on the server: they have nothing to start it with (no
    subscription, no unused Op Pass: `no_entitlement`, sharing is paid), or they already host
    `max_hosted_missions` (`mission_limit`). The app checks first and keeps the mission on the
    phone; returns whether it was set aside."""
    if deleted_rows.find(mission_id) is not None:
        return False
    if not can_share_new_mission(ctx.user):
        reason = NO_ENTITLEMENT
    elif at_mission_limit(ctx.user):
        reason = MISSION_LIMIT
    else:
        return False
    ctx.set_aside_operation(index, reason, mission_id)
    return True


def _refuse(code: str, index: int | None, detail: str, **extra) -> ApiError:
    data = ({} if index is None else {"index": index}) | extra
    return ApiError(code, detail, 422, data=data or None)


def invalid(index: int | None, detail: str) -> ApiError:
    return _refuse("invalid_operation", index, detail)


def forbidden(index: int, detail: str = "You can't make this change.") -> ApiError:
    return _refuse("forbidden_operation", index, detail)


def departing(index: int, reason: str, token, keep_copy: bool) -> ApiError:
    """`data.reason` says why, so a phone doesn't keep a copy of a mission it was force
    removed from; `data.token` names the departure (the copy's id derives from it) and
    `data.keep_copy` is the user's choice on a leave. With no token known, `data.token` is
    left out (never made up: each phone must build the same copy id), and the phone keeps
    its upload queued until one arrives."""
    extra = {} if token is None else {"token": str(token)}
    return _refuse(
        "mission_departing",
        index,
        "You are no longer a member of this mission. Copy it, then acknowledge the departure.",
        reason=reason,
        keep_copy=keep_copy,
        **extra,
    )


def lock_mission(mission_id) -> Mission | None:
    return Mission.objects.select_for_update().filter(pk=mission_id).first()


def departure_info(user: User, mission: Mission) -> tuple[str, uuid.UUID | None, bool] | None:
    """How the user is departing the mission, or None: (reason, token, keep_copy) from a
    departing member row, or from an ended membership (`MissionDeparture`) with no member row
    (another phone of the same account may not have copied the mission yet)."""
    member = MissionMember.objects.filter(mission=mission, user=user).first()
    if member is not None:
        if member.state != MissionMember.State.DEPARTING:
            return None
        ended = MissionDeparture.objects.filter(mission=mission, user=user).first()
        token = member.departure_token or (ended.token if ended else None)
        return (member.departure_reason or MissionMember.Reason.REMOVED, token, True)
    ended = MissionDeparture.objects.filter(mission=mission, user=user).first()
    if ended is None:
        return None
    return (ended.reason, ended.token, ended.keep_copy)


def is_departing(user: User, mission: Mission) -> bool:
    return departure_info(user, mission) is not None


def refuse_if_departing(ctx: Context, index: int, mission: Mission) -> None:
    """Raises `mission_departing` (reason, token, keep_copy) when the user is departing."""
    info = departure_info(ctx.user, mission)
    if info is not None:
        raise departing(index, *info)


def is_active_member(user: User, mission: Mission) -> bool:
    return (
        mission.deleted_at is None
        and MissionMember.objects.filter(
            mission=mission, user=user, state=MissionMember.State.ACTIVE
        ).exists()
    )


def is_owner_of_deleted(user: User, mission: Mission) -> bool:
    """The user owns this soft-deleted mission: their other device (or a retry) is still
    sending edits, which are set aside (stored), not refused."""
    return mission.deleted_at is not None and mission.owner_id == user.pk


def require_member(ctx: Context, index: int, mission: Mission) -> None:
    """Departing first (the device must copy the mission), then active membership of a mission
    that isn't deleted."""
    refuse_if_departing(ctx, index, mission)
    if not is_active_member(ctx.user, mission):
        raise forbidden(index)


def delete_time(data: dict, now_ms: int) -> int:
    """A DELETE's edit time: its `updated_at` when the device sent a usable one (DELETE data
    isn't validated), else the server's clock."""
    at = data.get("updated_at")
    if isinstance(at, int) and not isinstance(at, bool):
        return min(at, now_ms)
    return now_ms


def validated(index: int, serializer_class, data: dict, *, partial: bool) -> dict:
    serializer = serializer_class(data=data, partial=partial)
    if not serializer.is_valid():
        raise invalid(index, f"Operation {index} has invalid data: {_flatten(serializer.errors)}")
    return dict(serializer.validated_data)


def _flatten(errors) -> str:
    return "; ".join(
        f"{name}: {' '.join(str(m) for m in messages)}" for name, messages in errors.items()
    )


class TableHandler:
    """The rules for one shared table. Each method applies one operation or raises a 422
    `ApiError`; `id` is the row's UUID and `data` the operation's data ({} when absent).

    Every change it makes is logged (`missions.events`) in the batch's transaction; an
    operation that changes nothing logs nothing."""

    table: str
    subject: str

    def details(self, row) -> dict:
        """Display snapshots for the row's events: subject_name, item_kind, sidc."""
        return {"subject_name": row.name}

    def log(
        self, ctx, mission, row, action: str, at: int, columns=(), values=None, name=None
    ) -> None:
        """`name`: the row's name before an update, so a rename's event keeps both names."""
        ctx.touched.add(mission.pk)
        details = self.details(row)
        if name is not None:
            details["subject_name"] = name
        events.record(
            mission,
            ctx.user,
            subject=self.subject,
            subject_id=row.pk,
            action=action,
            occurred_at=at,
            fields=columns,
            values=events.snapshot(row, columns) if values is None else values,
            **details,
        )

    def log_write(self, ctx, mission, row, action: str, at: int, written, name=None) -> None:
        """Log a create (every value written) or an update (only if a real column was written).
        `name`: the row's name before an update."""
        columns = events.changed(written)
        if action == events.CREATED or columns:
            self.log(ctx, mission, row, action, at, columns, name=name)

    def put(self, ctx: Context, index: int, id: uuid.UUID, data: dict) -> None:
        raise invalid(index, f"PUT of {self.table} isn't supported yet.")

    def patch(self, ctx: Context, index: int, id: uuid.UUID, data: dict) -> None:
        raise invalid(index, f"PATCH of {self.table} isn't supported yet.")

    def delete(self, ctx: Context, index: int, id: uuid.UUID, data: dict) -> None:
        raise invalid(index, f"DELETE of {self.table} isn't supported yet.")


class MissionHandler(TableHandler):
    table = "missions"
    subject = events.MISSION
    fields = ("name", "updated_at")

    def _values(self, data: dict) -> dict:
        return {name: data[name] for name in self.fields if name in data}

    def put(self, ctx, index, id, data):
        self._put(ctx, index, id, data, retry=True)

    def _put(self, ctx, index, id, data, *, retry: bool):
        """`retry`: a create that loses a race with a concurrent insert is re-run once as an
        edit of the row that now exists."""
        mission = lock_mission(id)
        if mission is not None:
            refuse_if_departing(ctx, index, mission)
            if is_owner_of_deleted(ctx.user, mission):
                validated(index, MissionDataSerializer, data, partial=False)
                ctx.set_aside_operation(index, MISSION_DELETED, mission.pk)
                return
            if mission.deleted_at is not None or mission.owner_id != ctx.user.pk:
                raise forbidden(index, "Only the mission's owner can change it.")
        values = validated(index, MissionDataSerializer, data, partial=False)
        at = edit_time(values, ctx.now_ms)
        if mission is None:
            if deleted_rows.find(id) is not None:
                ctx.set_aside_operation(index, ROW_DELETED, id)
                return
            if set_aside_if_cannot_share(ctx, index, id):
                return
            mission = Mission(
                id=id,
                owner=ctx.user,
                created_by=ctx.user.public_id,
                created_at=values["created_at"],
            )
            written = apply_fields(mission, self._values(values), at)
            try:
                with transaction.atomic():
                    mission.save(force_insert=True)
            except IntegrityError:
                if not retry:
                    raise
                self._put(ctx, index, id, data, retry=False)
                return
            MissionMember.objects.create(mission=mission, user=ctx.user)
            self.log_write(
                ctx, mission, mission, events.CREATED, create_time(values, ctx.now_ms), written
            )
            return
        if set_aside_if_not_running(ctx, index, mission, at):
            return
        name = mission.name
        written = apply_fields(mission, self._values(values), at)
        mission.save()
        self.log_write(ctx, mission, mission, events.UPDATED, at, written, name=name)

    def patch(self, ctx, index, id, data):
        mission = lock_mission(id)
        if mission is None:
            validated(index, MissionDataSerializer, data, partial=True)
            if not set_aside_if_cannot_share(ctx, index, id):
                ctx.set_aside_operation(index, ROW_DELETED, id)
            return
        refuse_if_departing(ctx, index, mission)
        if is_owner_of_deleted(ctx.user, mission):
            validated(index, MissionDataSerializer, data, partial=True)
            ctx.set_aside_operation(index, MISSION_DELETED, mission.pk)
            return
        if mission.deleted_at is not None:
            raise forbidden(index, "This mission was deleted.")
        if mission.owner_id != ctx.user.pk:
            if not is_active_member(ctx.user, mission):
                raise forbidden(index)
            if set(data) & OWNER_ONLY_MISSION_COLUMNS:
                raise forbidden(index, "Only the mission's owner can change it.")
        values = validated(index, MissionDataSerializer, data, partial=True)
        at = edit_time(values, ctx.now_ms)
        if set_aside_if_not_running(ctx, index, mission, at):
            return
        name = mission.name
        written = apply_fields(mission, self._values(values), at)
        mission.save()
        self.log_write(ctx, mission, mission, events.UPDATED, at, written, name=name)

    def delete(self, ctx, index, id, data):
        mission = lock_mission(id)
        if mission is None:
            return  # already gone: a retry
        refuse_if_departing(ctx, index, mission)
        if mission.owner_id != ctx.user.pk:
            raise forbidden(index, "Only the mission's owner can delete it.")
        if mission.deleted_at is not None:
            return  # already deleted by this owner: a retry
        delete_mission(mission, ctx.user, occurred_at=delete_time(data, ctx.now_ms))


class _CreateRace(IntegrityError):
    """An insert lost a race with a concurrent insert of the same row; it was rolled back to
    its savepoint. Only this is retried: any other IntegrityError is a real error."""


def _insert(save) -> None:
    """Run one insert in a savepoint, turning its IntegrityError into a `_CreateRace`."""
    try:
        with transaction.atomic():
            save()
    except IntegrityError as error:
        raise _CreateRace(*error.args) from error


def _uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


class ChildHandler(TableHandler):
    """A row that belongs to a mission (items, overlays, overlay links).

    Every operation locks the row's mission, then (re)reads the row. Checks run in this order:
    a row in another mission than the operation says → forbidden; departing → mission_departing
    (before any deleted-mission handling, so the device copies the mission); the mission is live
    and the user isn't an active member → forbidden (so a deleted id isn't revealed to them); a
    PUT of a deleted id → set aside (row_deleted, so deletes stay final); mission gone, or soft
    deleted and the user is its owner → set aside; not an active member → forbidden. The data is
    validated before anything is set aside."""

    model: type
    data_serializer: type
    # Columns written field by field (latest edit wins). mission_id and created_at never change
    # once a row exists; created_by/updated_by are stamped by the server.
    fields: tuple[str, ...]
    stamps_updated_by = True

    def _locked(self, id) -> tuple[models.Model | None, Mission | None]:
        """The row and its locked mission, or (None, None) when the row doesn't exist."""
        mission_id = self.model.objects.filter(pk=id).values_list("mission_id", flat=True).first()
        if mission_id is None:
            return None, None
        mission = lock_mission(mission_id)
        row = self.model.objects.filter(pk=id).first()
        if mission is None or row is None:
            return None, None
        return row, mission

    def _values(self, values: dict) -> dict:
        return {name: values[name] for name in self.fields if name in values}

    def _write(self, ctx: Context, mission: Mission, row, values: dict) -> None:
        at = edit_time(values, ctx.now_ms)
        name = self.details(row)["subject_name"]
        written = apply_fields(row, self._values(values), at)
        if written:
            if self.stamps_updated_by:
                row.updated_by = ctx.user.public_id
            row.save()
            self.log_write(ctx, mission, row, events.UPDATED, at, written, name=name)

    def _check_unchanged(self, index: int, row, values: dict) -> None:
        if "mission_id" in values and values["mission_id"] != row.mission_id:
            raise forbidden(index, "A row can't move to another mission.")

    def put(self, ctx, index, id, data):
        self._put(ctx, index, id, data, retry=True)

    def _put(self, ctx, index, id, data, *, retry: bool):
        """`retry`: a create that loses a race with a concurrent insert is re-run once as an
        edit of the row that now exists."""
        row, mission = self._locked(id)
        if row is not None:
            claimed = _uuid(data.get("mission_id"))
            if claimed is not None and claimed != row.mission_id:
                raise forbidden(index, "A row can't move to another mission.")
            if self._set_aside_for_owner(ctx, index, mission, data, partial=False):
                return
            require_member(ctx, index, mission)
            values = validated(index, self.data_serializer, data, partial=False)
            self._check_unchanged(index, row, values)
            if set_aside_if_not_running(ctx, index, mission, edit_time(values, ctx.now_ms)):
                return
            self._write(ctx, mission, row, values)
            return
        claimed = _uuid(data.get("mission_id"))
        mission = lock_mission(claimed) if claimed is not None else None
        if mission is not None:
            refuse_if_departing(ctx, index, mission)
        # Before the deleted-ids check, so a deleted id isn't revealed to an outsider.
        if mission is not None and mission.deleted_at is None:
            if not is_active_member(ctx.user, mission):
                raise forbidden(index)
        values = validated(index, self.data_serializer, data, partial=False)
        gone = deleted_rows.find(id)
        if gone is not None:
            ctx.set_aside_operation(index, ROW_DELETED, gone.mission_id)
            return
        if mission is None and set_aside_if_cannot_share(ctx, index, values["mission_id"]):
            return
        if mission is None or mission.deleted_at is not None:
            ctx.set_aside_operation(index, MISSION_DELETED, values["mission_id"])
            return
        if set_aside_if_not_running(ctx, index, mission, edit_time(values, ctx.now_ms)):
            return
        try:
            self.create(ctx, index, id, mission, values)
        except _CreateRace:
            if not retry:
                raise
            self._put(ctx, index, id, data, retry=False)

    def _set_aside_for_owner(self, ctx, index, mission, data, *, partial: bool) -> bool:
        """Set aside an edit by the owner of a soft-deleted mission (departing checked first)."""
        if is_departing(ctx.user, mission) or not is_owner_of_deleted(ctx.user, mission):
            return False
        validated(index, self.data_serializer, data, partial=partial)
        ctx.set_aside_operation(index, MISSION_DELETED, mission.pk)
        return True

    def create(self, ctx: Context, index: int, id, mission: Mission, values: dict) -> None:
        """Insert the row. A concurrent insert of the same id raises `_CreateRace`, with the
        insert rolled back to its savepoint."""
        row = self.model(id=id, mission=mission, created_at=values["created_at"])
        row.created_by = ctx.user.public_id
        if self.stamps_updated_by:
            row.updated_by = ctx.user.public_id
        at = edit_time(values, ctx.now_ms)
        written = apply_fields(row, self._values(values), at)
        _insert(lambda: row.save(force_insert=True))
        self.log_write(ctx, mission, row, events.CREATED, create_time(values, ctx.now_ms), written)

    def patch(self, ctx, index, id, data):
        row, mission = self._locked(id)
        if row is None:
            validated(index, self.data_serializer, data, partial=True)
            ctx.set_aside_operation(index, ROW_DELETED, _uuid(data.get("mission_id")))
            return
        if self._set_aside_for_owner(ctx, index, mission, data, partial=True):
            return
        require_member(ctx, index, mission)
        values = validated(index, self.data_serializer, data, partial=True)
        self._check_unchanged(index, row, values)
        if set_aside_if_not_running(ctx, index, mission, edit_time(values, ctx.now_ms)):
            return
        self._write(ctx, mission, row, values)

    def delete(self, ctx, index, id, data):
        row, mission = self._locked(id)
        if row is None:
            return  # already gone: a retry, or another member deleted it
        if mission.pk in ctx.kept_missions:
            return  # the owner is deleting the mission; departing members must get it whole
        if not is_departing(ctx.user, mission) and is_owner_of_deleted(ctx.user, mission):
            ctx.set_aside_operation(index, MISSION_DELETED, mission.pk)
            return
        require_member(ctx, index, mission)
        at = delete_time(data, ctx.now_ms)
        if set_aside_if_not_running(ctx, index, mission, at):
            return
        link_handler = HANDLERS[MapItemOverlayHandler.table]
        for link in self.cascaded_links(
            row
        ):  # gone with the row; links deleted earlier aren't here
            link_handler.log(ctx, mission, link, events.DELETED, at)
        self.log(ctx, mission, row, events.DELETED, at)
        row.delete()

    def cascaded_links(self, row):
        """The overlay links the database deletes along with `row`."""
        return MapItemOverlay.objects.none()


class MapItemHandler(ChildHandler):
    table = "map_items"
    subject = events.MAP_ITEM
    model = MapItem
    data_serializer = MapItemDataSerializer
    fields = (
        "kind",
        "geometry",
        "sidc",
        "name",
        "notes",
        "style",
        "elevation_m",
        "threat_range_m",
        "horizontal_range_m",
        "vertical_range_ft",
        "updated_at",
    )

    def details(self, row):
        return {"subject_name": row.name, "item_kind": row.kind, "sidc": row.sidc}

    def cascaded_links(self, row):
        links = MapItemOverlay.objects.filter(map_item=row)
        return links.select_related("map_item", "overlay").order_by("created_at", "pk")


class OverlayHandler(ChildHandler):
    table = "overlays"
    subject = events.OVERLAY
    model = Overlay
    data_serializer = OverlayDataSerializer
    fields = ("name", "sort_order", "updated_at")
    stamps_updated_by = False  # overlays have created_by only (the device's columns)

    def cascaded_links(self, row):
        links = MapItemOverlay.objects.filter(overlay=row)
        return links.select_related("map_item", "overlay").order_by("created_at", "pk")


class MapItemOverlayHandler(ChildHandler):
    """A link has nothing to edit: once it exists a PUT or PATCH may only repeat it.

    A PUT of a pair that already exists under another id (two members linked it offline) records
    its id as an alias of that link; every later operation on the alias id applies to the link,
    so a DELETE from either device removes it."""

    table = "map_item_overlays"
    subject = events.MAP_ITEM_OVERLAY
    model = MapItemOverlay
    data_serializer = MapItemOverlayDataSerializer
    fields = ()
    stamps_updated_by = False
    link_columns = ("map_item_id", "overlay_id")

    def details(self, row):
        """Named like "Bridge → Phase 1", with the item's kind and symbol."""
        item, overlay = row.map_item, row.overlay
        return {
            "subject_name": f"{item.name or ''} → {overlay.name}",
            "item_kind": item.kind,
            "sidc": item.sidc,
        }

    def _locked(self, id):
        row, mission = super()._locked(id)
        if row is None:
            link_id = (
                MapItemOverlayAlias.objects.filter(pk=id).values_list("link_id", flat=True).first()
            )
            if link_id is not None:
                return super()._locked(link_id)
        return row, mission

    def _check_unchanged(self, index, row, values):
        super()._check_unchanged(index, row, values)
        for column in ("map_item_id", "overlay_id"):
            if column in values and values[column] != getattr(row, column):
                raise forbidden(index, "A link's item and overlay can't change.")

    def create(self, ctx, index, id, mission, values):
        item = MapItem.objects.filter(pk=values["map_item_id"]).first()
        overlay = Overlay.objects.filter(pk=values["overlay_id"]).first()
        if any(row is not None and row.mission_id != mission.pk for row in (item, overlay)):
            raise forbidden(index, "A link's item and overlay must be in the link's mission.")
        if item is None or overlay is None:
            ctx.set_aside_operation(index, LINKED_ROW_DELETED, mission.pk)
            return
        existing = MapItemOverlay.objects.filter(map_item=item, overlay=overlay).first()
        if existing is not None:
            # The same pair under another id (two members linked it): already there. Keep this
            # id so the device's later DELETE of it removes the link. Nothing changed: no event.
            alias = MapItemOverlayAlias(id=id, link=existing)
            _insert(lambda: alias.save(force_insert=True))
            return
        link = MapItemOverlay(
            id=id, mission=mission, map_item=item, overlay=overlay, created_at=values["created_at"]
        )
        _insert(lambda: link.save(force_insert=True))
        at = edit_time(values, ctx.now_ms)  # a link's edit time is its created_at
        linked = {column: str(getattr(link, column)) for column in self.link_columns}
        self.log(ctx, mission, link, events.CREATED, at, self.link_columns, linked)


HANDLERS: dict[str, TableHandler] = {
    handler.table: handler
    for handler in (MissionHandler(), MapItemHandler(), OverlayHandler(), MapItemOverlayHandler())
}


def _unstorable(text: str) -> bool:
    """Postgres text and jsonb can hold neither U+0000 nor a lone surrogate (which JSON's
    "\\ud800" escape can produce)."""
    return "\x00" in text or any("\ud800" <= ch <= "\udfff" for ch in text)


def _has_unstorable(value) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _unstorable(item):
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def ensure_storable(index: int, raw) -> None:
    """Refuse an operation holding a string the database can't store, before anything echoes
    it (an error detail, a size check, a set-aside copy)."""
    if _has_unstorable(raw):
        raise invalid(index, f"Operation {index} contains a null character or a lone surrogate.")


def parse_operation(index: int, raw) -> Operation:
    ensure_storable(index, raw)
    if not isinstance(raw, dict):
        raise invalid(index, f"Operation {index} isn't an object.")
    envelope = OperationEnvelopeSerializer(data=raw)
    if not envelope.is_valid():
        raise invalid(index, f"Operation {index} is malformed: {_flatten(envelope.errors)}")
    values = envelope.validated_data
    if values["type"] not in HANDLERS:
        raise invalid(index, f"Operation {index} has an unknown type.")
    data = values.get("data") or {}
    if values["op"] in ("PUT", "PATCH") and "data" not in raw:
        raise invalid(index, f"Operation {index} has no data.")
    return Operation(index, values["op"], values["type"], values["id"], dict(data))


def _missions_kept_for_others(user: User, operations: list[Operation]) -> set[uuid.UUID]:
    """Missions this batch's owner deletes while another member row (active or departing)
    exists: delete_mission will soft delete them, so their children must stay."""
    ids = {o.id for o in operations if o.type == "missions" and o.op == "DELETE"}
    kept = set()
    for mission in Mission.objects.select_for_update().filter(pk__in=ids, owner=user):
        if mission.members.exclude(user=user).exists():
            kept.add(mission.pk)
    return kept


def apply_batch(user: User, operations: list, *, batch_id: uuid.UUID) -> UploadResult:
    parsed = [parse_operation(i, raw) for i, raw in enumerate(operations)]
    with transaction.atomic():
        ctx = Context(
            user=user,
            now_ms=int(time.time() * 1000),
            batch_id=batch_id,
            operations=operations,
        )
        ctx.kept_missions = _missions_kept_for_others(user, parsed)
        for operation in parsed:
            handler = HANDLERS[operation.type]
            method = getattr(handler, operation.op.lower())
            method(ctx, operation.index, operation.id, operation.data)
        note_activity(ctx.touched)
    return UploadResult(set_aside=ctx.set_aside)


def storable_text(text: str) -> str:
    """`text` with U+0000 and lone surrogates written as JSON-style escapes (kept, not dropped),
    so Postgres can store it. Other text is unchanged."""
    if not _unstorable(text):
        return text
    text = text.replace("\x00", "\\u0000")
    return "".join(f"\\u{ord(ch):04x}" if "\ud800" <= ch <= "\udfff" else ch for ch in text)


def store_refusal(user: User, body: str, code: str, index: int | None, detail: str) -> None:
    """Keep a refused batch. Called outside the batch's (rolled back) transaction. Every string
    is made storable first, so nothing in a refusal can stop the body being kept."""
    RefusedUpload.objects.create(
        user=user,
        body=storable_text(body),
        code=storable_text(str(code))[:64],
        index=index,
        detail=storable_text(str(detail)),
    )
