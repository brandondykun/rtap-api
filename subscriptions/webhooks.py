"""The RevenueCat webhook: a store purchase changed for a customer.

RevenueCat sends the Authorization header set on the webhook; only that exact value is accepted.
It treats any answer but 200 as a failure and retries about five times over 80 minutes, so a
customer that can't be fetched answers 503 and the event is tried again."""

import hmac
import logging

from django.conf import settings
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import ApiError

from .revenuecat import RevenueCatError
from .store import process_event

logger = logging.getLogger(__name__)


class RevenueCatWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(exclude=True)
    def post(self, request):
        expected = settings.REVENUECAT_WEBHOOK_AUTH
        if not expected:
            raise Http404
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), expected.encode()):
            raise ApiError("not_authenticated", "Wrong webhook authorization.", 401)
        payload = request.data
        event = payload.get("event") if isinstance(payload, dict) else None
        if not isinstance(event, dict) or not event.get("id"):
            raise ApiError("invalid", "Expected a RevenueCat event.", 400)
        try:
            record = process_event(payload)
        except RevenueCatError as error:
            logger.warning("RevenueCat event %s not processed: %s", event["id"], error)
            raise ApiError(
                "store_unavailable", "Couldn't fetch the customer; retry.", 503
            ) from error
        return Response({"id": record.id, "processed": True})
