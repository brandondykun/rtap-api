"""Request and response shapes of `POST sync/upload/`.

The view reads and checks the raw body itself (so a refused body is stored exactly as sent);
these serializers validate each operation's `data` and describe the endpoint in the schema.
Unknown keys in `data` are ignored (newer app versions). `created_by`/`updated_by` are never
fields: the server sets them to the acting user's public ID.
"""

from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema_serializer
from rest_framework import serializers

OPS = ("PUT", "PATCH", "DELETE")
BIGINT_MAX = 2**63 - 1


def millis(**kwargs) -> serializers.IntegerField:
    return serializers.IntegerField(min_value=0, max_value=BIGINT_MAX, **kwargs)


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


def table_operations(table: str, prefix: str, put_data, patch_data) -> list:
    """The schema of a table's operations: one component per op, so a PATCH's data has no
    required columns while a PUT's has. `put_data`/`patch_data` are serializer instances."""
    return [
        _operation(table, "PUT", f"{prefix}PutOperation", put_data),
        _operation(table, "PATCH", f"{prefix}PatchOperation", patch_data),
        _operation(table, "DELETE", f"{prefix}DeleteOperation"),
    ]


def _free_form_data():
    # Map data operations get their own data serializers with their handlers (Task 6).
    return serializers.DictField()


OPERATION_SERIALIZERS = [
    *table_operations(
        "missions",
        "Mission",
        MissionDataSerializer(),
        MissionPatchDataSerializer(help_text="The columns to set."),
    ),
    *table_operations("map_items", "MapItem", _free_form_data(), _free_form_data()),
    *table_operations("overlays", "Overlay", _free_form_data(), _free_form_data()),
    *table_operations("map_item_overlays", "MapItemOverlay", _free_form_data(), _free_form_data()),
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
    reason = serializers.CharField(help_text="Why it wasn't applied, e.g. row_deleted.")


class UploadResponseSerializer(serializers.Serializer):
    set_aside = SetAsideSerializer(
        many=True, help_text="Operations not applied because another member got there first."
    )
