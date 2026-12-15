from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import AgreeTermsSerializer, UserSerializer
from accounts.terms import current_versions, record_agreement, terms_unavailable
from core.exceptions import ApiError
from core.schema import error_responses


class AgreeTermsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Account"],
        summary="Agree to the current Terms and Privacy",
        description=(
            "Record that the signed-in user agreed to the current Terms and Privacy Policy. Send"
            " the versions the person was shown; if either is no longer the current version the"
            " answer is 409 `terms_changed` with the current versions in `data`, so the app can"
            " show the new text and ask again. Agreeing again to the current pair records"
            " nothing new. 503 `terms_unavailable` means no version of one of them is published."
            " Works before the email is confirmed. Returns the user."
        ),
        request=AgreeTermsSerializer,
        responses={200: UserSerializer, **error_responses(400, 401, 409, 503)},
    )
    def post(self, request):
        serializer = AgreeTermsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        versions = current_versions()
        if versions is None:
            raise terms_unavailable()
        terms, privacy = versions
        shown = serializer.validated_data
        if shown["terms"] != terms.version or shown["privacy"] != privacy.version:
            raise ApiError(
                "terms_changed",
                "The Terms or Privacy Policy changed while you were reading. Read the new"
                " version, then agree.",
                status.HTTP_409_CONFLICT,
                data={"terms": str(terms.version), "privacy": str(privacy.version)},
            )
        user = request.user
        with transaction.atomic():
            latest = user.terms_acceptances.order_by("-accepted_at", "-pk").first()
            if latest is None or (latest.terms_id, latest.privacy_id) != (terms.pk, privacy.pk):
                record_agreement(user, terms, privacy)
        return Response(UserSerializer(user, context={"request": request}).data)
