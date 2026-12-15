"""DRF authentication from an `Authorization: Bearer <access token>` header."""

from django.core.exceptions import ValidationError
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from core.exceptions import ApiError

from .models import Session
from .sessions import user_can_use_sessions
from .terms import allowed_while_behind, needs_terms, terms_needed_error
from .tokens import decode, session_revoked, token_invalid


def _failed(error: ApiError) -> AuthenticationFailed:
    # AuthenticationFailed (not ApiError) so DRF adds WWW-Authenticate and keeps the 401.
    return AuthenticationFailed(detail=str(error.detail), code=error.get_codes())


class BearerAuthentication(BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        header = get_authorization_header(request)
        if not header:
            return None
        try:
            parts = header.decode("latin-1").split()
        except UnicodeDecodeError:
            raise _failed(token_invalid()) from None
        if len(parts) != 2 or parts[0] != self.keyword:
            raise _failed(token_invalid())

        try:
            claims = decode(parts[1], "access")
        except ApiError as error:
            raise _failed(error) from None

        try:
            session = Session.objects.select_related("user").get(
                pk=claims["sid"], user_id=claims["sub"]
            )
        except (Session.DoesNotExist, ValueError, ValidationError):
            raise _failed(token_invalid()) from None
        if not session.is_live or not user_can_use_sessions(session.user):
            raise _failed(session_revoked())
        self._check_terms(request, session.user)

        request.session_obj = session
        return session.user, claims

    @staticmethod
    def _check_terms(request, user):
        # A plain ApiError (not AuthenticationFailed), so it stays a 403. With no resolved
        # route (e.g. a request built by hand) there's nothing to judge, so nothing is refused.
        match = request.resolver_match
        if match is None or allowed_while_behind(match.url_name, request.method):
            return
        if needs_terms(user):
            raise terms_needed_error()

    def authenticate_header(self, request):
        return self.keyword
