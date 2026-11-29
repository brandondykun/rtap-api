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
