import math

from django.core.exceptions import PermissionDenied
from django.http import Http404
from rest_framework import exceptions


class ApiError(exceptions.APIException):
    """An error with a stable machine-readable code and optional extra data."""

    def __init__(self, code: str, detail: str, status_code: int, data: dict | None = None):
        super().__init__(detail=detail, code=code)
        self.status_code = status_code
        self.data = data


def _code(exc: exceptions.APIException) -> str:
    codes = exc.get_codes()
    return codes if isinstance(codes, str) else exc.default_code


def api_exception_handler(exc, context):
    """Render every DRF error as {"code", "detail", "fields"?, "data"?}."""
    # Imported here: rest_framework.views loads DEFAULT_AUTHENTICATION_CLASSES, whose
    # authentication class imports ApiError from this module (a circular import otherwise).
    from rest_framework.views import exception_handler

    response = exception_handler(exc, context)
    if response is None:
        return None

    # DRF converts these internally without rebinding the caller's exc; mirror it.
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, PermissionDenied):
        exc = exceptions.PermissionDenied()

    if isinstance(exc, exceptions.ValidationError):
        fields = response.data
        if not isinstance(fields, dict):
            fields = {"non_field_errors": fields}
        response.data = {"code": "invalid", "detail": "Invalid input.", "fields": fields}
        return response

    body = {"code": _code(exc), "detail": str(exc.detail)}
    if isinstance(exc, ApiError) and exc.data:
        body["data"] = exc.data
    elif isinstance(exc, exceptions.Throttled) and exc.wait is not None:
        body["data"] = {"retry_after": math.ceil(exc.wait)}
    response.data = body
    return response
