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
from accounts.models import Session, TermsAcceptance, User
from accounts.serializers import (
    AuthResponseSerializer,
    ChangeEmailSerializer,
    CodeSerializer,
    LoginSerializer,
    RefreshSerializer,
    RegisterSerializer,
    TokenPairSerializer,
    UserSerializer,
    auth_response,
)
from core.exceptions import ApiError
from core.models import LegalDocument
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
        tags=["Auth"],
        summary="Create an account",
        description=(
            "Create an account with an email and password and sign in on this device. Returns the"
            " user and a token pair. A 6-digit confirmation code is emailed; the account can sign"
            " in right away, but sharing needs a confirmed email (see Confirm email). An email"
            " that belongs to an account scheduled for deletion gets 403 with the date it will"
            " be deleted, so the app can offer to restore it. `accepted_terms` must be true; the"
            " server records the current Terms and Privacy Policy versions the person agreed to"
            " (never a version from the app). 503 `terms_unavailable` means no version of one of"
            " them is published yet."
        ),
        request=RegisterSerializer,
        responses={201: AuthResponseSerializer, **error_responses(400, 403, 429, 503)},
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

        terms = LegalDocument.objects.current(LegalDocument.Kind.TERMS)
        privacy = LegalDocument.objects.current(LegalDocument.Kind.PRIVACY)
        if terms is None or privacy is None:
            raise ApiError(
                "terms_unavailable",
                "The Terms and Privacy Policy aren't available right now. Try again later.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    email,
                    data["password"],
                    preferred_callsign=data.get("preferred_callsign", ""),
                )
                TermsAcceptance.objects.create(user=user, terms=terms, privacy=privacy)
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
        tags=["Auth"],
        summary="Sign in",
        description=(
            "Sign in with email and password and start a new session on this device. Returns the"
            " user and a token pair. Wrong credentials get 401; an account scheduled for deletion"
            " gets 403 so the app can offer to restore it."
        ),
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
        tags=["Auth"],
        summary="Refresh tokens",
        description=(
            "Swap a refresh token for a new token pair when the access token expires. Refresh"
            " tokens rotate: each one works once, and the app must store the new pair. After a"
            " lost response, keep the previous token and retry with it: shortly after, it gets a"
            " working pair; later (say, back online hours on), it gets one once, until the app"
            " refreshes with its newest token again. Reusing an old token otherwise ends the"
            " whole session (401), which means sign in again."
        ),
        request=RefreshSerializer,
        responses={200: TokenPairSerializer, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pair = sessions.refresh(serializer.validated_data["refresh"])
        return Response(TokenPairSerializer(pair).data)


class LogoutView(APIView):
    @extend_schema(
        tags=["Auth"],
        summary="Sign out",
        description=(
            "End the current session. Its refresh token stops working; other devices stay"
            " signed in. Needs the access token."
        ),
        request=None,
        responses={204: None, **error_responses(401)},
    )
    def post(self, request):
        sessions.revoke(request.session_obj, Session.RevokeReason.SIGN_OUT)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ConfirmEmailView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(
        tags=["Auth"],
        summary="Confirm email",
        description=(
            "Confirm the account's email with the 6-digit code that was emailed at sign-up."
            " Returns a new token pair whose access token carries the confirmation; use it from"
            " now on. Needs the access token."
        ),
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

    @extend_schema(
        tags=["Auth"],
        summary="Resend confirmation code",
        description=(
            "Email a new confirmation code. The previous code stops working. Too soon after the"
            " last one gets 429 with how long to wait. Needs the access token."
        ),
        request=None,
        responses={204: None, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        user = request.user
        if user.email_confirmed:
            raise ApiError("already_confirmed", "This email is already confirmed.", 400)
        wait = codes.can_send(user, CONFIRM_EMAIL)
        if wait:
            raise Throttled(wait=wait)
        emails.send_confirm_email(user, codes.issue_code(user, CONFIRM_EMAIL))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChangeEmailView(ThrottledView):
    throttle_scope = "auth_code"

    @extend_schema(
        tags=["Auth"],
        summary="Change email before confirming",
        description=(
            "Fix a mistyped email, only before it is confirmed. Sends a new confirmation code to"
            " the new address; the old code stops working. Same wait as Resend confirmation code:"
            " too soon after the last code gets 429 with how long to wait. An email that belongs"
            " to another account gets 400. Returns the updated user. Needs the access token."
        ),
        request=ChangeEmailSerializer,
        responses={200: UserSerializer, **error_responses(400, 401, 429)},
    )
    def post(self, request):
        serializer = ChangeEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        user = request.user
        if user.email_confirmed:
            raise ApiError("already_confirmed", "This email is already confirmed.", 400)
        if User.objects.filter(email=email).exclude(pk=user.pk).exists():
            raise email_taken()
        wait = codes.can_send(user, CONFIRM_EMAIL)
        if wait:
            raise Throttled(wait=wait)
        user.email = email
        try:
            with transaction.atomic():
                user.save(update_fields=["email"])
        except IntegrityError:
            raise email_taken() from None
        emails.send_confirm_email(user, codes.issue_code(user, CONFIRM_EMAIL))
        return Response(UserSerializer(user).data)


class JwksView(OpenView):
    @extend_schema(
        operation_id="v1_auth_jwks_retrieve",
        tags=["Auth"],
        summary="Token signing keys",
        description=(
            "The public keys that verify this API's access tokens (JWKS). For other services"
            " that need to check a token, such as PowerSync. No sign-in needed."
        ),
        request=None,
        responses={
            200: inline_serializer(
                "Jwks", {"keys": serializers.ListField(child=serializers.DictField())}
            )
        },
    )
    def get(self, request):
        return Response(keys.jwks())
