from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from . import store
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
        fields = ["plan", "source", "expires_at", "seats", "period"]
        read_only_fields = fields
        extra_kwargs = {"expires_at": {"help_text": "Empty: it never ends."}}

    period = serializers.SerializerMethodField(
        help_text="A store subscription: how often it renews. Empty for a free grant."
    )

    @extend_schema_field(serializers.ChoiceField(choices=store.PERIODS, allow_null=True))
    def get_period(self, obj) -> str | None:
        return store.period(obj.store_product_id)


class OpPassSerializer(_SeatsMixin, serializers.ModelSerializer):
    class Meta:
        model = Subscription
        fields = ["id", "plan", "source", "created_at", "seats", "mission", "expires_at"]
        read_only_fields = fields
        extra_kwargs = {
            "mission": {"help_text": "The mission it was used on; empty while unused."},
            "expires_at": {"help_text": "When it runs out; empty while unused."},
        }
