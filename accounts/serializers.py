from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers

from core.site_settings import get_site_settings
from subscriptions.access import active_subscription, last_ended_at, op_passes
from subscriptions.serializers import OpPassSerializer, SubscriptionSerializer

from .identity import normalize_callsign
from .models import User
from .terms import needs_terms


class UserSerializer(serializers.ModelSerializer):
    email_confirmed = serializers.BooleanField(read_only=True)
    needs_terms = serializers.SerializerMethodField(
        help_text="True when the user hasn't agreed to the current Terms and Privacy Policy."
    )
    subscription = serializers.SerializerMethodField()
    live_locations = serializers.SerializerMethodField(
        help_text="Whether live locations are switched on for this server."
    )
    op_passes = serializers.SerializerMethodField(
        help_text="The user's Op Passes, newest first: each covers one mission."
    )
    max_hosted_missions = serializers.SerializerMethodField(
        help_text="Missions one host can keep on the server, running or stopped: sharing another "
        "needs one deleted first."
    )
    subscription_ended_at = serializers.SerializerMethodField(
        help_text="When the user's most recent subscription that has ended ended; null if none has."
    )

    class Meta:
        model = User
        extra_kwargs = {
            "first_name": {
                "error_messages": {"max_length": "First name can be up to 40 characters."}
            },
            "last_name": {
                "error_messages": {"max_length": "Last name can be up to 40 characters."}
            },
            "rank": {"error_messages": {"max_length": "Rank can be up to 24 characters."}},
        }
        fields = [
            "id",
            "email",
            "email_confirmed",
            "needs_terms",
            "public_id",
            "preferred_callsign",
            "first_name",
            "last_name",
            "rank",
            "date_joined",
            "subscription",
            "subscription_ended_at",
            "op_passes",
            "live_locations",
            "max_hosted_missions",
        ]
        read_only_fields = ["id", "email", "public_id", "date_joined"]

    @extend_schema_field(serializers.BooleanField())
    def get_needs_terms(self, obj):
        return needs_terms(obj)

    @extend_schema_field(serializers.BooleanField())
    def get_live_locations(self, obj):
        return settings.LIVE_LOCATIONS_ENABLED

    @extend_schema_field(serializers.IntegerField())
    def get_max_hosted_missions(self, obj):
        return get_site_settings().max_hosted_missions

    @extend_schema_field(SubscriptionSerializer(allow_null=True))
    def get_subscription(self, obj):
        subscription = active_subscription(obj)
        return SubscriptionSerializer(subscription).data if subscription else None

    @extend_schema_field(OpPassSerializer(many=True))
    def get_op_passes(self, obj):
        return OpPassSerializer(op_passes(obj), many=True).data

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_subscription_ended_at(self, obj):
        ended = last_ended_at(obj)
        return serializers.DateTimeField().to_representation(ended) if ended else None

    def validate_preferred_callsign(self, value: str) -> str:
        try:
            return normalize_callsign(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from None


@extend_schema_serializer(component_name="TokenPair")
class TokenPairSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    access_expires_at = serializers.DateTimeField()
    refresh_expires_at = serializers.DateTimeField()


@extend_schema_serializer(component_name="AuthResponse")
class AuthResponseSerializer(serializers.Serializer):
    user = UserSerializer()
    tokens = TokenPairSerializer()


def auth_response(user, pair) -> dict:
    """The AuthResponse body for a user and a freshly issued TokenPair."""
    return AuthResponseSerializer({"user": user, "tokens": pair}).data


CALLSIGN_NEEDED = "Choose a callsign: it's what your team sees."


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    preferred_callsign = serializers.CharField(
        max_length=40,
        help_text="Required: what the person's team sees. Letters, digits, spaces or hyphens.",
        error_messages={"required": CALLSIGN_NEEDED, "blank": CALLSIGN_NEEDED},
    )
    device_label = serializers.CharField(required=False, allow_blank=True, max_length=100)
    accepted_terms = serializers.BooleanField(
        help_text="Must be true: the person agrees to the Terms and Privacy Policy. The server"
        " records the current versions of both; the app never sends a version."
    )

    def validate_preferred_callsign(self, value: str) -> str:
        try:
            return normalize_callsign(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from None

    def validate_accepted_terms(self, value: bool) -> bool:
        if value is not True:
            raise serializers.ValidationError("You need to agree to the Terms and Privacy Policy.")
        return value


class AgreeTermsSerializer(serializers.Serializer):
    terms = serializers.DateField(help_text="The Terms version the person was shown (YYYY-MM-DD).")
    privacy = serializers.DateField(
        help_text="The Privacy Policy version the person was shown (YYYY-MM-DD)."
    )


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    device_label = serializers.CharField(required=False, allow_blank=True, max_length=100)


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class CodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=6)


class ChangeEmailSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class ResetPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    code = serializers.CharField(max_length=6)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    device_label = serializers.CharField(required=False, allow_blank=True, max_length=100)


@extend_schema_serializer(component_name="PublicUser")
class PublicUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["public_id", "preferred_callsign"]
        read_only_fields = fields


class DeleteAccountSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)


class RestoreSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    device_label = serializers.CharField(required=False, allow_blank=True, max_length=100)


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
