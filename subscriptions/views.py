"""Development-only test grants: try sharing on any tier, or with an Op Pass, without paying.

Every endpoint here is 404 unless SUBSCRIPTION_TEST_GRANTS is on (never in production)."""

from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsEmailConfirmed
from core.schema import error_responses
from missions.sharing import host_cover_changed

from .models import Subscription
from .serializers import OpPassSerializer, SubscriptionSerializer

# A test grant without `minutes` stays on until it is turned off: in practice, for good.
TEST_GRANT_LENGTH = timedelta(days=3650)


class TestGrantRequestSerializer(serializers.Serializer):
    plan = serializers.ChoiceField(
        choices=Subscription.Plan.choices,
        default=Subscription.Plan.BATTALION,
        help_text="The tier. Battalion when left out.",
    )
    minutes = serializers.IntegerField(
        required=False,
        min_value=1,
        help_text="End the grant after this many minutes, to try a lapse. Left out: it stays on.",
    )


class TestPassRequestSerializer(serializers.Serializer):
    plan = serializers.ChoiceField(
        choices=Subscription.Plan.choices,
        default=Subscription.Plan.SQUAD,
        help_text="The pass's tier. Squad when left out.",
    )


class DevOnlyView(APIView):
    permission_classes = [IsAuthenticated, IsEmailConfirmed]

    def check_permissions(self, request):
        # Off means the endpoint does not exist, whoever asks.
        if not settings.SUBSCRIPTION_TEST_GRANTS:
            raise Http404
        super().check_permissions(request)


def active_dev_grants(user, now):
    """The user's dev test subscriptions still on (dev_grant's can have no end)."""
    return Subscription.objects.filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now),
        user=user,
        kind=Subscription.Kind.SUBSCRIPTION,
        source=Subscription.Source.DEV,
    )


class TestSubscriptionView(DevOnlyView):
    @extend_schema(
        tags=["Account"],
        summary="Turn the test subscription on (development only)",
        description=(
            "Development only: grants the signed-in user a test subscription (source `dev`) on"
            " `plan`, so sharing can be tried without payment. Without `minutes` it stays on"
            " until it is turned off; with `minutes` it ends after that long. A test"
            " subscription already on for the same plan, without `minutes`, is kept and returned"
            " with 200. Otherwise any test subscription on is ended and a new one returned with"
            " 201. Other subscriptions stay. 404 when test grants are switched off."
        ),
        request=TestGrantRequestSerializer,
        responses={
            200: SubscriptionSerializer,
            201: SubscriptionSerializer,
            **error_responses(400, 401, 403, 404),
        },
    )
    def post(self, request):
        params = TestGrantRequestSerializer(data=request.data or {})
        params.is_valid(raise_exception=True)
        plan, minutes = params.validated_data["plan"], params.validated_data.get("minutes")
        now = timezone.now()
        running = active_dev_grants(request.user, now)
        if minutes is None:
            same = running.filter(plan=plan).order_by("-expires_at").first()
            if same is not None:
                return Response(SubscriptionSerializer(same).data)
        running.update(expires_at=now)
        length = TEST_GRANT_LENGTH if minutes is None else timedelta(minutes=minutes)
        created = Subscription.objects.create(
            user=request.user,
            plan=plan,
            source=Subscription.Source.DEV,
            starts_at=now,
            expires_at=now + length,
            note="Test grant",
        )
        return Response(SubscriptionSerializer(created).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Account"],
        summary="Turn the test subscription off (development only)",
        description=(
            "Development only: ends the signed-in user's test subscriptions now. Other"
            " subscriptions stay. 204 whether or not one was on. 404 when test grants are"
            " switched off."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def delete(self, request):
        now = timezone.now()
        active_dev_grants(request.user, now).update(expires_at=now)
        host_cover_changed(request.user.pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TestOpPassView(DevOnlyView):
    @extend_schema(
        tags=["Account"],
        summary="Add a test Op Pass (development only)",
        description=(
            "Development only: gives the signed-in user an unused Op Pass (source `dev`) on"
            " `plan`. 404 when test grants are switched off."
        ),
        request=TestPassRequestSerializer,
        responses={201: OpPassSerializer, **error_responses(400, 401, 403, 404)},
    )
    def post(self, request):
        params = TestPassRequestSerializer(data=request.data or {})
        params.is_valid(raise_exception=True)
        created = Subscription.objects.create(
            user=request.user,
            plan=params.validated_data["plan"],
            kind=Subscription.Kind.OP_PASS,
            source=Subscription.Source.DEV,
            starts_at=timezone.now(),
            expires_at=None,
            note="Test pass",
        )
        return Response(OpPassSerializer(created).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        tags=["Account"],
        summary="Remove the test Op Passes (development only)",
        description=(
            "Development only: deletes the signed-in user's test Op Passes. Other passes stay."
            " 204 whether or not there were any. 404 when test grants are switched off."
        ),
        request=None,
        responses={204: None, **error_responses(401, 403, 404)},
    )
    def delete(self, request):
        Subscription.objects.filter(
            user=request.user, kind=Subscription.Kind.OP_PASS, source=Subscription.Source.DEV
        ).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
