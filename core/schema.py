from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from missions.models import MissionDeparture

# Every `code` an error response can carry. The app's generated client switches on these, so
# a new code is a contract change: add it here when you start raising it.
ERROR_CODES = (
    # Validation
    "invalid",
    # Authentication (401)
    "invalid_credentials",
    "token_invalid",
    "session_revoked",
    "not_authenticated",
    # Forbidden (403)
    "email_not_confirmed",
    "account_pending_deletion",
    "account_disabled",
    "permission_denied",
    "sharing_disabled",
    "not_mission_owner",
    "subscription_required",
    "callsign_required",
    "not_allowed_to_invite",
    # Codes and accounts (400)
    "invalid_code",
    "code_expired",
    "too_many_attempts",
    "email_taken",
    "already_confirmed",
    "not_pending_deletion",
    # Registration
    "terms_unavailable",
    # Missions
    "user_not_found",
    "cannot_invite_self",
    "already_member",
    "already_invited",
    "mission_full",
    "join_code_invalid",
    "already_requested",
    "owner_cannot_leave",
    # Live locations
    "location_stopped",
    # Sync upload
    "batch_too_large",
    "invalid_operation",
    "forbidden_operation",
    "operation_too_large",
    "mission_departing",
    # Sync pass (503)
    "sync_unavailable",
    # Raised by DRF itself for malformed requests
    "not_found",
    "method_not_allowed",
    "not_acceptable",
    "unsupported_media_type",
    "parse_error",
    "throttled",
)


@extend_schema_serializer(component_name="ErrorData")
class ErrorDataSerializer(serializers.Serializer):
    deletion_due_at = serializers.DateTimeField(
        required=False, help_text="With account_pending_deletion: when the account is deleted."
    )
    retry_after = serializers.IntegerField(
        required=False, help_text="With throttled: seconds to wait before retrying."
    )
    index = serializers.IntegerField(
        required=False,
        help_text="With a refused upload (422): the position of the refused operation, when known.",
    )
    stopped_at = serializers.DateTimeField(
        required=False,
        help_text="With location_stopped: when the owner stopped everyone's location sharing;"
        " send it back as `ack_stop` once sharing is turned on again.",
    )
    reason = serializers.ChoiceField(
        # The departure reasons (MissionDeparture.Reason), one enum with the departures list's.
        choices=MissionDeparture.Reason.choices,
        required=False,
        help_text=(
            "With mission_departing: why the user is departing. With force_removed the device"
            " keeps no copy."
        ),
    )


@extend_schema_serializer(component_name="Error")
class ErrorSerializer(serializers.Serializer):
    code = serializers.ChoiceField(choices=ERROR_CODES)
    detail = serializers.CharField()
    fields = serializers.DictField(required=False)
    data = ErrorDataSerializer(required=False)


def error_responses(*statuses: int) -> dict[int, type[ErrorSerializer]]:
    return dict.fromkeys(statuses, ErrorSerializer)
