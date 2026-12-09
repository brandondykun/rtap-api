from rest_framework import serializers


class PositionSerializer(serializers.Serializer):
    """A phone's position, the socket's `position` message without `type`.

    Documents the request body; the view validates it with ``live.protocol.parse`` so the socket
    and this endpoint share one set of rules."""

    lat = serializers.FloatField(min_value=-90, max_value=90)
    lon = serializers.FloatField(min_value=-180, max_value=180)
    heading = serializers.FloatField(
        allow_null=True,
        min_value=0,
        max_value=360,
        help_text="True degrees, 0 up to (not including) 360; null when unknown. Required.",
    )
    accuracy = serializers.FloatField(min_value=0, help_text="Metres.")
    at = serializers.IntegerField(help_text="When the fix was taken, ms since epoch.")
    # A CharField, not a ChoiceField: an enum here would rename the subscriptions `source` enum
    # in the schema (name collision). The view validates it with ``live.protocol.parse``.
    source = serializers.CharField(
        required=False,
        default="live",
        help_text="`live` or `background`. `background` is sent while the app is not in use and"
        " does not count as mission activity. Defaults to `live`.",
    )
    ack_stop = serializers.CharField(
        required=False,
        allow_null=True,
        help_text="Acknowledges a stop request by its id, or null.",
    )
