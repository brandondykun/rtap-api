from datetime import date

from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import LegalDocument
from .schema import error_responses
from .serializers import LegalDocumentSerializer, LegalVersionSerializer

KIND = OpenApiParameter(
    "kind",
    OpenApiTypes.STR,
    OpenApiParameter.PATH,
    enum=[kind for kind, _ in LegalDocument.Kind.choices],
    description="`terms` or `privacy`.",
)
VERSION = OpenApiParameter(
    "version",
    OpenApiTypes.DATE,
    OpenApiParameter.PATH,
    description="A version date, `YYYY-MM-DD`.",
)


class LegalView(APIView):
    # Public. Authentication is off so a stale Authorization header can't fail it.

    authentication_classes = []
    permission_classes = [AllowAny]

    def published(self, kind: str):
        if kind not in LegalDocument.Kind.values:
            raise Http404
        return LegalDocument.objects.filter(kind=kind, published_at__isnull=False)


class CurrentLegalView(LegalView):
    @extend_schema(
        operation_id="v1_legal_current_retrieve",
        tags=["Legal"],
        summary="Current Terms or Privacy Policy",
        description=(
            "The newest published version of the Terms (`terms`) or the Privacy Policy"
            " (`privacy`), with its full text in Markdown. The version is a date, shown as"
            " 'Updated <version>'. 404 when none is published. No sign-in needed."
        ),
        parameters=[KIND],
        responses={200: LegalDocumentSerializer, **error_responses(404)},
    )
    def get(self, request, kind):
        document = self.published(kind).order_by("-version").first()
        if document is None:
            raise Http404
        return Response(LegalDocumentSerializer(document).data)


class LegalVersionsView(LegalView):
    @extend_schema(
        operation_id="v1_legal_versions_list",
        tags=["Legal"],
        summary="Versions of the Terms or Privacy Policy",
        description=(
            "Every published version of the Terms or the Privacy Policy, newest first, without"
            " the text. No sign-in needed."
        ),
        parameters=[KIND],
        responses={200: LegalVersionSerializer(many=True), **error_responses(404)},
    )
    def get(self, request, kind):
        documents = self.published(kind).order_by("-version")
        return Response(LegalVersionSerializer(documents, many=True).data)


class LegalVersionView(LegalView):
    @extend_schema(
        operation_id="v1_legal_version_retrieve",
        tags=["Legal"],
        summary="A version of the Terms or Privacy Policy",
        description=(
            "One published version of the Terms or the Privacy Policy, word for word, so what"
            " someone agreed to can be shown later. 404 for an unpublished or unknown version."
            " No sign-in needed."
        ),
        parameters=[KIND, VERSION],
        responses={200: LegalDocumentSerializer, **error_responses(404)},
    )
    def get(self, request, kind, version):
        try:
            when = date.fromisoformat(version)
        except ValueError:
            raise Http404 from None
        document = self.published(kind).filter(version=when).first()
        if document is None:
            raise Http404
        return Response(LegalDocumentSerializer(document).data)
