from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from .models import LegalDocument


@extend_schema_serializer(component_name="LegalDocument")
class LegalDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = LegalDocument
        fields = ["kind", "version", "title", "body", "published_at"]
        read_only_fields = fields


@extend_schema_serializer(component_name="LegalVersion")
class LegalVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = LegalDocument
        fields = ["kind", "version", "title", "published_at"]
        read_only_fields = fields
