from unittest.mock import ANY

import pytest
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework.exceptions import (
    NotAuthenticated,
    PermissionDenied,
    Throttled,
    ValidationError,
)

from core.exceptions import ApiError, api_exception_handler
from core.permissions import IsEmailConfirmed
from core.schema import ErrorSerializer, error_responses


def handler(exc):
    return api_exception_handler(exc, {})


def test_validation_error_shape():
    resp = handler(ValidationError({"email": ["bad"]}))
    assert resp.status_code == 400
    assert resp.data == {"code": "invalid", "detail": ANY, "fields": {"email": ["bad"]}}


def test_api_error_with_data():
    resp = handler(
        ApiError(
            "account_pending_deletion",
            "Scheduled.",
            403,
            {"deletion_due_at": "2026-12-11T00:00:00Z"},
        )
    )
    assert resp.status_code == 403
    assert resp.data == {
        "code": "account_pending_deletion",
        "detail": "Scheduled.",
        "data": {"deletion_due_at": "2026-12-11T00:00:00Z"},
    }


def test_api_error_without_data():
    resp = handler(ApiError("email_taken", "Taken.", 400))
    assert resp.data == {"code": "email_taken", "detail": "Taken."}


def test_not_authenticated_shape():
    resp = handler(NotAuthenticated())
    assert resp.status_code == 401
    assert resp.data["code"] == "not_authenticated"


def test_throttled_has_retry_after():
    resp = handler(Throttled(wait=11.2))
    assert resp.status_code == 429
    assert resp.data["code"] == "throttled"
    assert resp.data["data"] == {"retry_after": 12}


def test_unhandled_exception_returns_none():
    assert handler(RuntimeError("boom")) is None


def test_is_email_confirmed(rf, user, unconfirmed_user):
    permission = IsEmailConfirmed()
    request = rf.get("/")
    request.user = user
    assert permission.has_permission(request, None) is True

    request.user = unconfirmed_user
    with pytest.raises(PermissionDenied) as exc_info:
        permission.has_permission(request, None)
    assert exc_info.value.get_codes() == "email_not_confirmed"
    resp = handler(exc_info.value)
    assert resp.status_code == 403
    assert resp.data["code"] == "email_not_confirmed"


def test_error_responses_maps_statuses():
    assert error_responses(400, 401) == {400: ErrorSerializer, 401: ErrorSerializer}


def test_django_http404_maps_to_not_found():
    resp = handler(Http404())
    assert resp.status_code == 404
    assert resp.data["code"] == "not_found"


def test_django_permission_denied_maps_to_permission_denied():
    resp = handler(DjangoPermissionDenied())
    assert resp.status_code == 403
    assert resp.data["code"] == "permission_denied"
