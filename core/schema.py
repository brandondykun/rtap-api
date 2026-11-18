from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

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
    # Codes and accounts (400)
    "invalid_code",
    "code_expired",
    "too_many_attempts",
    "email_taken",
    "already_confirmed",
    "not_pending_deletion",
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


@extend_schema_serializer(component_name="Error")
class ErrorSerializer(serializers.Serializer):
    code = serializers.ChoiceField(choices=ERROR_CODES)
    detail = serializers.CharField()
    fields = serializers.DictField(required=False)
    data = ErrorDataSerializer(required=False)


def error_responses(*statuses: int) -> dict[int, type[ErrorSerializer]]:
    return dict.fromkeys(statuses, ErrorSerializer)
