"""Request and response shapes of `POST sync/upload/`.

The view reads and checks the raw body itself (so a refused body is stored exactly as sent);
these serializers validate each operation's `data` and describe the endpoint in the schema.
Unknown keys in `data` are ignored (newer app versions). `created_by`/`updated_by` are never
fields: the server sets them to the acting user's public ID.
"""

import json

from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema_serializer
from rest_framework import serializers

OPS = ("PUT", "PATCH", "DELETE")

# Set-aside reasons (the device shows the user why an edit didn't land).
ROW_DELETED = "row_deleted"  # the row the operation edits is gone
MISSION_DELETED = "mission_deleted"  # its mission is gone (or soft deleted: the owner's edits)
LINKED_ROW_DELETED = "linked_row_deleted"  # a link's item or overlay is gone
# an edit to someone else's mission made while the uploader had no active subscription
# No longer given (a member's own lapse no longer matters); older stored set-asides keep it.
EDITED_WHILE_LAPSED = "edited_while_lapsed"
# A member's edit to a mission that wasn't running, made outside its latest run.
MISSION_NOT_RUNNING = "mission_not_running"
# A mission (or its rows) the server doesn't have, from someone with nothing to start it with:
# no subscription and no unused Op Pass. The phone keeps it, on the phone only.
NO_ENTITLEMENT = "no_entitlement"
# A new mission from a host already at the site's limit (`max_hosted_missions`). The phone keeps it.
MISSION_LIMIT = "mission_limit"
# The owner's edit to a mission nothing pays for (no subscription, no Op Pass lasting on it): the
# mission is frozen on the server. Same value as `entitlements.NOT_COVERED`.
NOT_COVERED = "not_covered"
SET_ASIDE_REASONS = (
    ROW_DELETED,
    MISSION_DELETED,
    LINKED_ROW_DELETED,
    EDITED_WHILE_LAPSED,
    MISSION_NOT_RUNNING,
    NO_ENTITLEMENT,
    MISSION_LIMIT,
    NOT_COVERED,
)
BIGINT_MAX = 2**63 - 1
INT_MIN, INT_MAX = -(2**31), 2**31 - 1


def millis(**kwargs) -> serializers.IntegerField:
    return serializers.IntegerField(min_value=0, max_value=BIGINT_MAX, **kwargs)


class TextField(serializers.CharField):
    """Text kept exactly as sent: no trimming, and only a string (no number coerced to text)."""

    def __init__(self, **kwargs):
        kwargs.setdefault("trim_whitespace", False)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


def _reject_constant(name: str):
    raise ValueError(name)


class JsonTextField(TextField):
    """JSON kept as text, byte for byte; it must parse (strict JSON: no NaN or Infinity)."""

    default_error_messages = {"not_json": "Must be JSON text."}

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            json.loads(value, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            self.fail("not_json")
        return value


@extend_schema_serializer(component_name="MissionPutData")
class MissionDataSerializer(serializers.Serializer):
    """A mission's columns as a PUT sends them; a PATCH sends any of them."""

    name = serializers.CharField(max_length=256, allow_blank=True, trim_whitespace=False)
    created_at = millis(help_text="Client time in ms. Kept from the first PUT.")
    updated_at = millis(help_text="Client time in ms; the edit time for field-by-field conflicts.")


def patch_data(put_data: type[serializers.Serializer], component: str):
    """The PATCH shape of a table's PUT data serializer: the same fields, none required."""
    fields = {
        name: field.__class__(*field._args, **{**field._kwargs, "required": False})
        for name, field in put_data._declared_fields.items()
    }
    name = put_data.__name__.replace("DataSerializer", "PatchDataSerializer")
    return extend_schema_serializer(component_name=component)(
        type(name, (serializers.Serializer,), fields)
    )


MissionPatchDataSerializer = patch_data(MissionDataSerializer, "MissionPatchData")


class OperationEnvelopeSerializer(serializers.Serializer):
    """The parts every operation shares; `type` is checked against the registered tables."""

    op = serializers.ChoiceField(choices=OPS)
    type = serializers.CharField()
    id = serializers.UUIDField()
    data = serializers.DictField(required=False, allow_null=True)


# Each operation component pins `op` and `type` to one value. Those one-value enums are named
# in SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"] (UploadOp*Enum, UploadType*Enum); a new
# table adds its entry there.
def _operation(table: str, op: str, component: str, data=None):
    fields = {
        "op": serializers.ChoiceField(choices=[op]),
        "type": serializers.ChoiceField(choices=[table]),
        "id": serializers.UUIDField(help_text="The row's client-generated UUID."),
    }
    if data is not None:
        fields["data"] = data
    return extend_schema_serializer(component_name=component)(
        type(f"{component}Serializer", (serializers.Serializer,), fields)
    )


@extend_schema_serializer(component_name="DeleteData")
class DeleteDataSerializer(serializers.Serializer):
    """A DELETE's optional data: only its edit time is read (anything else is ignored)."""

    updated_at = millis(
        required=False, help_text="Client time in ms of the delete; the server's clock if absent."
    )


def table_operations(table: str, prefix: str, put_data, patch_data) -> list:
    """The schema of a table's operations: one component per op, so a PATCH's data has no
    required columns while a PUT's has. `put_data`/`patch_data` are serializer instances."""
    return [
        _operation(table, "PUT", f"{prefix}PutOperation", put_data),
        _operation(table, "PATCH", f"{prefix}PatchOperation", patch_data),
        _operation(
            table, "DELETE", f"{prefix}DeleteOperation", DeleteDataSerializer(required=False)
        ),
    ]


@extend_schema_serializer(component_name="MapItemPutData")
class MapItemDataSerializer(serializers.Serializer):
    """A map item's columns as a PUT sends them; a PATCH sends any of them. `kind` and `sidc`
    are free text (newer apps may add kinds and symbols)."""

    mission_id = serializers.UUIDField(help_text="Can't change once the item exists.")
    kind = TextField(max_length=32, allow_blank=True)
    geometry = JsonTextField(max_length=1_000_000, help_text="JSON text, stored byte for byte.")
    sidc = TextField(max_length=32, allow_blank=True, allow_null=True, required=False)
    name = TextField(max_length=256, allow_blank=True, allow_null=True, required=False)
    notes = TextField(max_length=20_000, allow_blank=True, allow_null=True, required=False)
    style = JsonTextField(
        max_length=20_000, allow_null=True, required=False, help_text="JSON text, or null."
    )
    elevation_m = serializers.FloatField(allow_null=True, required=False)
    threat_range_m = serializers.FloatField(allow_null=True, required=False)
    horizontal_range_m = serializers.FloatField(allow_null=True, required=False)
    vertical_range_ft = serializers.FloatField(allow_null=True, required=False)
    created_at = millis(help_text="Client time in ms. Kept from the first PUT.")
    updated_at = millis(help_text="Client time in ms; the edit time for field-by-field conflicts.")


@extend_schema_serializer(component_name="OverlayPutData")
class OverlayDataSerializer(serializers.Serializer):
    """An overlay's columns as a PUT sends them; a PATCH sends any of them. Names needn't be
    unique (two members offline can each make "Phase 1")."""

    mission_id = serializers.UUIDField(help_text="Can't change once the overlay exists.")
    name = TextField(max_length=256, allow_blank=True)
    sort_order = serializers.IntegerField(min_value=INT_MIN, max_value=INT_MAX)
    created_at = millis(help_text="Client time in ms. Kept from the first PUT.")
    updated_at = millis(help_text="Client time in ms; the edit time for field-by-field conflicts.")


@extend_schema_serializer(component_name="MapItemOverlayPutData")
class MapItemOverlayDataSerializer(serializers.Serializer):
    """A link between an item and an overlay of the same mission. None of its columns change
    once it exists."""

    mission_id = serializers.UUIDField()
    map_item_id = serializers.UUIDField()
    overlay_id = serializers.UUIDField()
    created_at = millis(help_text="Client time in ms; the link's edit time.")


MapItemPatchDataSerializer = patch_data(MapItemDataSerializer, "MapItemPatchData")
OverlayPatchDataSerializer = patch_data(OverlayDataSerializer, "OverlayPatchData")
MapItemOverlayPatchDataSerializer = patch_data(
    MapItemOverlayDataSerializer, "MapItemOverlayPatchData"
)


OPERATION_SERIALIZERS = [
    *table_operations(
        "missions",
        "Mission",
        MissionDataSerializer(),
        MissionPatchDataSerializer(help_text="The columns to set."),
    ),
    *table_operations(
        "map_items",
        "MapItem",
        MapItemDataSerializer(),
        MapItemPatchDataSerializer(help_text="The columns to set."),
    ),
    *table_operations(
        "overlays",
        "Overlay",
        OverlayDataSerializer(),
        OverlayPatchDataSerializer(help_text="The columns to set."),
    ),
    *table_operations(
        "map_item_overlays",
        "MapItemOverlay",
        MapItemOverlayDataSerializer(),
        MapItemOverlayPatchDataSerializer(help_text="Columns of an existing link can't change."),
    ),
]


class UploadSerializer(serializers.Serializer):
    operations = PolymorphicProxySerializer(
        component_name="Operation",
        serializers=OPERATION_SERIALIZERS,
        # No discriminator: each component is pinned by its single `op` and `type` values.
        resource_type_field_name=None,
        many=True,
        help_text="One local transaction, applied in order and all or nothing.",
    )


class SetAsideSerializer(serializers.Serializer):
    index = serializers.IntegerField(help_text="The operation's position in the batch.")
    reason = serializers.ChoiceField(
        choices=SET_ASIDE_REASONS,
        help_text=(
            "Why it wasn't applied: row_deleted (the row is gone), mission_deleted (its mission"
            " is gone, or you deleted it), linked_row_deleted (a link's item or overlay is gone),"
            " edited_while_lapsed (a mission you don't own was edited while your subscription"
            " had ended; no longer given), mission_not_running (a mission you don't own wasn't"
            " running, and the edit wasn't made during its latest run), no_entitlement (a new"
            " mission from someone with no subscription or unused Op Pass), mission_limit (a new"
            " mission from a host already at the site's limit), not_covered (your own mission"
            " isn't covered by a subscription or an Op Pass, so it is frozen on the server)."
        ),
    )


class UploadResponseSerializer(serializers.Serializer):
    set_aside = SetAsideSerializer(
        many=True, help_text="Operations not applied because another member got there first."
    )


# The device tables whose text columns have a length limit, by the serializer that checks them.
_LIMITED_TABLES = {
    "missions": MissionDataSerializer,
    "map_items": MapItemDataSerializer,
    "overlays": OverlayDataSerializer,
}


def field_limits() -> dict[str, dict[str, int]]:
    """Each table's column length limits, read off the data serializers (so the app checks
    exactly what an upload would refuse). Only columns with a max_length are listed."""
    return {
        table: {
            name: field.max_length
            for name, field in serializer().fields.items()
            if getattr(field, "max_length", None) is not None
        }
        for table, serializer in _LIMITED_TABLES.items()
    }
