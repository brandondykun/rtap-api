from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import Throttled
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import codes, emails, keys, sessions
from accounts.auth import check_credentials, pending_deletion_error
from accounts.models import Session, User
from accounts.serializers import (
    AuthResponseSerializer,
    CodeSerializer,
    LoginSerializer,
    RefreshSerializer,
    RegisterSerializer,
    TokenPairSerializer,
    auth_response,
)
from core.exceptions import ApiError
from core.schema import error_responses
from core.throttling import SiteScopedRateThrottle

CONFIRM_EMAIL = "confirm_email"


def email_taken() -> ApiError:
    return ApiError("email_taken", "An account with this email already exists.", 400)


class OpenView(APIView):
    # A public endpoint. Authentication is off so a stale Authorization header can't fail it.

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [SiteScopedRateThrottle]


class ThrottledView(APIView):
    throttle_classes = [SiteScopedRateThrottle]


class RegisterView(OpenView):
    throttle_scope = "auth_register"

    @extend_schema(
        request=RegisterSerializer,
        responses={201: AuthResponseSerializer, **error_responses(400, 403, 429)},
    )
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        email = data["email"].strip().lower()

        existing = User.objects.filter(email=email).first()
        if existing is not None:
            if existing.pending_deletion:
                raise pending_deletion_error(existing)
            raise email_taken()

        try:
            validate_password(data["password"], user=User(email=email))
        except DjangoValidationError as error:
            raise serializers.ValidationError({"password": error.messages}) from None

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    email,
                    data["password"],
                    preferred_callsign=data.get("preferred_callsign", ""),
                )
        except IntegrityError:
            raise ApiError(
                "email_taken", "An account with this email already exists.", 400
            ) from None

        emails.send_confirm_email(user, codes.issue_code(user, CONFIRM_EMAIL))
        pair = sessions.start_session(user, data.get("device_label", ""))
        return Response(auth_response(user, pair), status=status.HTTP_201_CREATED)


class LoginView(OpenView):
    throttle_scope = "auth_login"

    @extend_schema(
        request=LoginSerializer,
        responses={200: AuthResponseSerializer, **error_responses(400, 401, 403, 429)},
    )
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = check_credentials(data["email"], data["password"])
        pair = sessions.start_session(user, data.get("device_label", ""))
        return Response(auth_response(user, pair))


class RefreshView(OpenView):
    throttle_scope = "auth_refresh"

    @extend_schema(
        request=RefreshSerializer,
        responses={200: TokenPairSerializer, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pair = sessions.refresh(serializer.validated_data["refresh"])
        return Response(TokenPairSerializer(pair).data)


class LogoutView(APIView):
    @extend_schema(request=None, responses={204: None, **error_responses(401)})
    def post(self, request):
        sessions.revoke(request.session_obj, Session.RevokeReason.SIGN_OUT)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ConfirmEmailView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(
        request=CodeSerializer,
        responses={200: AuthResponseSerializer, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = CodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        if user.email_confirmed:
            raise ApiError("already_confirmed", "This email is already confirmed.", 400)
        codes.verify_code(user, CONFIRM_EMAIL, serializer.validated_data["code"])
        user.email_confirmed_at = timezone.now()
        user.save(update_fields=["email_confirmed_at"])
        pair = sessions.reissue(request.session_obj)
        return Response(auth_response(user, pair))


class ResendConfirmEmailView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(request=None, responses={204: None, **error_responses(400, 401, 429)})
    def post(self, request):
        user = request.user
        if user.email_confirmed:
            raise ApiError("already_confirmed", "This email is already confirmed.", 400)
        wait = codes.can_send(user, CONFIRM_EMAIL)
        if wait:
            raise Throttled(wait=wait)
        emails.send_confirm_email(user, codes.issue_code(user, CONFIRM_EMAIL))
        return Response(status=status.HTTP_204_NO_CONTENT)


class JwksView(OpenView):
    @extend_schema(
        operation_id="v1_auth_jwks_retrieve",
        request=None,
        responses={
            200: inline_serializer(
                "Jwks", {"keys": serializers.ListField(child=serializers.DictField())}
            )
        },
    )
    def get(self, request):
        return Response(keys.jwks())
