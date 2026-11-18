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


@extend_schema_serializer(component_name="MissionData")
class MissionDataSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=256, allow_blank=True, trim_whitespace=False)
    created_at = millis(help_text="Client time in ms. Kept from the first PUT.")
    updated_at = millis(help_text="Client time in ms; the edit time for field-by-field conflicts.")


class OperationEnvelopeSerializer(serializers.Serializer):
    """The parts every operation shares; `type` is checked against the registered tables."""

    op = serializers.ChoiceField(choices=OPS)
    type = serializers.CharField()
    id = serializers.UUIDField()
    data = serializers.DictField(required=False, allow_null=True)


def _operation_serializer(table: str, data_serializer, component: str):
    class OperationSerializer(serializers.Serializer):
        op = serializers.ChoiceField(choices=OPS)
        type = serializers.ChoiceField(choices=[table])
        id = serializers.UUIDField(help_text="The row's client-generated UUID.")
        data = data_serializer

    return extend_schema_serializer(component_name=component)(OperationSerializer)


def _free_form_data():
    # Map data operations get their own data serializers with their handlers.
    return serializers.DictField(required=False, allow_null=True)


OPERATION_SERIALIZERS = {
    "missions": _operation_serializer(
        "missions",
        MissionDataSerializer(
            required=False, help_text="Required on PUT; the columns to set on PATCH."
        ),
        "MissionOperation",
    ),
    "map_items": _operation_serializer("map_items", _free_form_data(), "MapItemOperation"),
    "overlays": _operation_serializer("overlays", _free_form_data(), "OverlayOperation"),
    "map_item_overlays": _operation_serializer(
        "map_item_overlays", _free_form_data(), "MapItemOverlayOperation"
    ),
}


class UploadSerializer(serializers.Serializer):
    operations = PolymorphicProxySerializer(
        component_name="Operation",
        serializers=OPERATION_SERIALIZERS,
        resource_type_field_name="type",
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
