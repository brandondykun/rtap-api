"""Credential checks shared by every endpoint that takes an email and password."""

from django.contrib.auth.hashers import check_password, make_password
from rest_framework.fields import DateTimeField

from core.exceptions import ApiError

from .models import User

_dummy_hash: str | None = None


def _dummy_password_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = make_password("rtap-dummy-password")
    return _dummy_hash


def invalid_credentials() -> ApiError:
    return ApiError("invalid_credentials", "Incorrect email or password.", 401)


def pending_deletion_error(user: User) -> ApiError:
    due = user.deletion_due_at
    data = {"deletion_due_at": DateTimeField().to_representation(due)} if due else None
    return ApiError(
        "account_pending_deletion", "This account is scheduled for deletion.", 403, data
    )


def check_credentials(email: str, password: str, allow_pending: bool = False) -> User:
    """Return the user for a correct email and password, else raise an ApiError.

    A pending-deletion account raises account_pending_deletion unless allow_pending is set.
    The password hasher always runs, so timing does not reveal whether the account exists.
    """
    user = User.objects.filter(email=(email or "").strip().lower()).first()
    if user is None:
        check_password(password, _dummy_password_hash())
        raise invalid_credentials()
    if not user.check_password(password):
        raise invalid_credentials()
    if not user.is_active:
        raise ApiError("account_disabled", "This account has been disabled.", 403)
    if user.pending_deletion and not allow_pending:
        raise pending_deletion_error(user)
    return user
