from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .entitlements import tier_seats
from .models import Subscription


class _SeatsMixin(serializers.Serializer):
    seats = serializers.SerializerMethodField(
        help_text="Players a mission on this tier may have, the host included."
    )

    @extend_schema_field(serializers.IntegerField())
    def get_seats(self, obj) -> int:
        return tier_seats(obj.plan)


class SubscriptionSerializer(_SeatsMixin, serializers.ModelSerializer):
    class Meta:
        model = Subscription
        fields = ["plan", "source", "expires_at", "seats"]
        read_only_fields = fields
        extra_kwargs = {"expires_at": {"help_text": "Empty: it never ends."}}


class OpPassSerializer(_SeatsMixin, serializers.ModelSerializer):
    class Meta:
        model = Subscription
        fields = ["id", "plan", "source", "created_at", "seats", "mission", "expires_at"]
        read_only_fields = fields
        extra_kwargs = {
            "mission": {"help_text": "The mission it was used on; empty while unused."},
            "expires_at": {"help_text": "When it runs out; empty while unused."},
        }
