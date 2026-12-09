from django.db import connection
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

# Answered by core.middleware.HealthCheckMiddleware (any Host); the view below documents it in the
# schema and answers if the middleware is ever bypassed.
HEALTH_PATH = "/api/v1/health/"


def database_ok() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return False
    return True


@extend_schema(
    tags=["Health"],
    summary="Health check",
    description=(
        "Returns `ok` when the server is running and can reach the database, and 503 when the"
        " database is unavailable. Used by the hosting platform's health check. No sign-in needed."
    ),
    responses={
        200: inline_serializer("Health", fields={"status": serializers.CharField()}),
        503: inline_serializer("HealthError", fields={"status": serializers.CharField()}),
    },
)
@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    """Liveness + database check used by App Platform's health check."""
    if not database_ok():
        return Response(
            {"status": "database unavailable"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response({"status": "ok"})
