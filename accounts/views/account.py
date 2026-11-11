from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from accounts import lifecycle, sessions
from accounts.auth import check_credentials, invalid_credentials
from accounts.models import User
from accounts.serializers import (
    AuthResponseSerializer,
    DeleteAccountSerializer,
    RestoreSerializer,
    auth_response,
)
from accounts.views.auth import OpenView, ThrottledView
from core.exceptions import ApiError
from core.schema import error_responses


def not_pending_deletion() -> ApiError:
    return ApiError("not_pending_deletion", "This account is not scheduled for deletion.", 400)


class DeleteAccountView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(
        request=DeleteAccountSerializer,
        responses={204: None, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = DeleteAccountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        if not user.check_password(serializer.validated_data["password"]):
            raise serializers.ValidationError({"password": ["Incorrect password."]})
        lifecycle.schedule_deletion(user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class RestoreAccountView(OpenView):
    throttle_scope = "auth_login"

    @extend_schema(
        request=RestoreSerializer,
        responses={200: AuthResponseSerializer, **error_responses(400, 401, 403, 429)},
    )
    def post(self, request):
        serializer = RestoreSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = check_credentials(data["email"], data["password"], allow_pending=True)
        if not user.pending_deletion:
            raise not_pending_deletion()
        with transaction.atomic():
            # Re-checked under the row lock: the purge job may have deleted the account (or a
            # parallel request restored it) since check_credentials read it.
            if not lifecycle.restore(user):
                if User.objects.filter(pk=user.pk).exists():
                    raise not_pending_deletion()
                raise invalid_credentials()
            pair = sessions.start_session(user, data.get("device_label", ""))
        return Response(auth_response(user, pair))
