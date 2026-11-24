from datetime import timedelta

from django.conf import settings
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses

from .access import active_subscription
from .models import Subscription
from .serializers import SubscriptionSerializer


class TestSubscriptionView(APIView):
    permission_classes = [IsAuthenticated, IsEmailConfirmed]

    def check_permissions(self, request):
        # Off means the endpoint does not exist, whoever asks.
        if not settings.SUBSCRIPTION_TEST_GRANTS:
            raise Http404
        super().check_permissions(request)

    @extend_schema(
        tags=["Account"],
        summary="Grant a test subscription (development only)",
        description=(
            "Development only: grants the signed-in user a short test subscription"
            " (SUBSCRIPTION_TEST_MINUTES, source `dev`) so sync can be tried without payment."
            " Returns 201 with the new subscription, or 200 with the current one when one is"
            " already active. 404 when test grants are switched off."
        ),
        request=None,
        responses={
            200: SubscriptionSerializer,
            201: SubscriptionSerializer,
            **error_responses(401, 403, 404),
        },
    )
    def post(self, request):
        current = active_subscription(request.user)
        if current is not None:
            return Response(SubscriptionSerializer(current).data)
        now = timezone.now()
        created = Subscription.objects.create(
            user=request.user,
            source=Subscription.Source.DEV,
            starts_at=now,
            expires_at=now + timedelta(minutes=settings.SUBSCRIPTION_TEST_MINUTES),
            note="Test grant",
        )
        return Response(SubscriptionSerializer(created).data, status=status.HTTP_201_CREATED)
