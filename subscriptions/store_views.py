"""Store purchases: the RevenueCat webhook, and the app's refresh after a purchase.

The webhook: a store purchase changed for a customer. RevenueCat sends the Authorization header
set on the webhook; only that exact value is accepted. It treats any answer but 200 as a failure
and retries about five times over 80 minutes, so a customer that can't be fetched answers 503
and the event is tried again."""

import hmac
import logging

from django.conf import settings
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import UserSerializer
from accounts.views.auth import ThrottledView
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses

from .revenuecat import RevenueCatError
from .store import process_event, refresh_customer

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


class RefreshPurchasesView(ThrottledView):
    permission_classes = [IsAuthenticated, IsEmailConfirmed]
    throttle_scope = "purchase_refresh"

    @extend_schema(
        tags=["Account"],
        summary="Refresh my store purchases",
        description=(
            "Call after a purchase or restore in the app: the server fetches the signed-in"
            " user's purchases from RevenueCat (their app user id is the public ID), mirrors"
            " them, and answers with the profile, `subscription` and `op_passes` updated. Access"
            " only ever comes from the server. 503 `purchases_unavailable` when the server isn't"
            " set up for purchases, 503 `store_unavailable` when RevenueCat can't be reached (try"
            " again). Rate limited."
        ),
        request=None,
        responses={200: UserSerializer, **error_responses(401, 403, 429, 503)},
    )
    def post(self, request):
        if not settings.REVENUECAT_API_KEY:
            raise ApiError("purchases_unavailable", "Purchases aren't available right now.", 503)
        try:
            refresh_customer(request.user)
        except RevenueCatError as error:
            logger.warning("Purchases of %s not refreshed: %s", request.user.public_id, error)
            raise ApiError(
                "store_unavailable",
                "Couldn't check your purchases with the store. Try again in a minute.",
                503,
            ) from error
        request.user.refresh_from_db()
        return Response(UserSerializer(request.user).data)
