from rest_framework import serializers

from core.models import LegalDocument


class CreateMissionSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=100)
    start = serializers.BooleanField(default=False)


class PublishLegalSerializer(serializers.Serializer):
    kinds = serializers.ListField(
        child=serializers.ChoiceField(choices=LegalDocument.Kind.choices),
        allow_empty=False,
    )

    def validate_kinds(self, kinds):
        if len(set(kinds)) != len(kinds):
            raise serializers.ValidationError("Each kind may appear once.")
        return kinds
