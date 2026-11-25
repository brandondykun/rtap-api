from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.tokens import encode_sync
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from core.site_settings import get_site_settings
from missions.serializers import SyncTokenSerializer
from missions.upload_serializers import field_limits
from subscriptions.access import require_subscription


class SyncTokenView(APIView):
    permission_classes = [IsAuthenticated, IsEmailConfirmed]

    @extend_schema(
        request=None,
        responses={200: SyncTokenSerializer, **error_responses(401, 403, 503)},
        tags=["Sync"],
        summary="Get a sync pass",
        description=(
            "A short-lived pass (a few minutes, never past the end of the subscription) for"
            " connecting to PowerSync at `endpoint`, with the upload `limits` to check edits"
            " against before queueing them. Ask again when it expires.\n\n"
            "- **403 `subscription_required`:** no active subscription; sync is off.\n"
            "- **503 `sync_unavailable`:** this server doesn't offer sync."
        ),
    )
    def post(self, request):
        subscription = require_subscription(request.user)
        if not settings.POWERSYNC_URL:
            raise ApiError("sync_unavailable", "Sync isn't available on this server.", 503)
        token, expires_at = encode_sync(request.user, subscription.expires_at)
        site = get_site_settings()
        body = {
            "token": token,
            "expires_at": expires_at,
            "endpoint": settings.POWERSYNC_URL,
            "limits": {
                "max_upload_bytes": site.max_upload_bytes,
                "max_upload_operations": site.max_upload_operations,
                "fields": field_limits(),
            },
        }
        return Response(SyncTokenSerializer(body).data)
