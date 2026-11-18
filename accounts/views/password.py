from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from accounts import codes, emails, lifecycle, sessions
from accounts.models import Session, User
from accounts.serializers import (
    AuthResponseSerializer,
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    ResetPasswordSerializer,
    auth_response,
)
from accounts.views.auth import OpenView, ThrottledView
from core.exceptions import ApiError
from core.schema import error_responses

RESET_PASSWORD = "reset_password"


def check_new_password(password: str, user: User) -> None:
    try:
        validate_password(password, user=user)
    except DjangoValidationError as error:
        raise serializers.ValidationError({"new_password": error.messages}) from None


class ForgotPasswordView(OpenView):
    throttle_scope = "auth_code"

    @extend_schema(
        tags=["Auth"],
        summary="Forgot password",
        description=(
            "Email a 6-digit password reset code to this address. Always returns 204, whether or"
            " not an account exists, so the response never reveals who has an account. Then call"
            " Reset password with the code."
        ),
        request=ForgotPasswordSerializer,
        responses={204: None, **error_responses(400, 429)},
    )
    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        user = User.objects.filter(email=email).first()
        # Always 204, so the response never reveals whether the account exists.
        if user is not None and user.is_active and not codes.can_send(user, RESET_PASSWORD):
            emails.send_reset_password(user, codes.issue_code(user, RESET_PASSWORD))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResetPasswordView(OpenView):
    throttle_scope = "auth_code"

    @extend_schema(
        tags=["Auth"],
        summary="Reset password",
        description=(
            "Set a new password with the code from Forgot password, and sign in on this device."
            " Every other session is signed out. It also confirms the email and cancels a"
            " scheduled account deletion."
        ),
        request=ResetPasswordSerializer,
        responses={200: AuthResponseSerializer, **error_responses(400, 429)},
    )
    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        email = data["email"].strip().lower()

        # Order: validate the password against a stand-in user first (no lookup, so weak
        # passwords look the same for every email and never burn a code), then look up the
        # user and verify the code, then apply the change.
        check_new_password(data["new_password"], User(email=email))

        user = User.objects.filter(email=email).first()
        if user is None or not user.is_active:
            raise ApiError("invalid_code", "Invalid code.", 400)

        # Outside any atomic block: verify_code commits its own attempt count and used_at,
        # which an outer rollback would undo.
        codes.verify_code(user, RESET_PASSWORD, data["code"])

        with transaction.atomic():
            # Lock the row first: if the purge job deleted the account after the lookup, stop
            # here; if it hasn't yet, it waits and then sees the restored account and skips it.
            if not User.objects.select_for_update().filter(pk=user.pk).exists():
                raise ApiError("invalid_code", "Invalid code.", 400)
            user.set_password(data["new_password"])
            if user.email_confirmed_at is None:
                user.email_confirmed_at = timezone.now()
            user.save(update_fields=["password", "email_confirmed_at"])
            lifecycle.restore(user)
            sessions.revoke_all(user, Session.RevokeReason.PASSWORD_RESET)
            pair = sessions.start_session(user, data.get("device_label", ""))
        return Response(auth_response(user, pair))


class ChangePasswordView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(
        tags=["Account"],
        summary="Change password",
        description=(
            "Change the password, given the current one. This device stays signed in; every"
            " other session is signed out."
        ),
        request=ChangePasswordSerializer,
        responses={204: None, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        if not user.check_password(data["current_password"]):
            raise serializers.ValidationError({"current_password": ["Incorrect password."]})
        check_new_password(data["new_password"], user)
        with transaction.atomic():
            # Lock the row first: if the purge job deleted the account after the lookup, stop
            # here; if it hasn't yet, it waits and then sees the restored account and skips it.
            if not User.objects.select_for_update().filter(pk=user.pk).exists():
                raise ApiError("invalid_code", "Invalid code.", 400)
            user.set_password(data["new_password"])
            user.save(update_fields=["password"])
            sessions.revoke_all(
                user, Session.RevokeReason.PASSWORD_CHANGE, except_session=request.session_obj
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
