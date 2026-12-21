from rest_framework import serializers

from accounts.models import EmailCode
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


class FreshAccountSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8)
    confirmed = serializers.BooleanField(default=True)
    callsign = serializers.CharField(max_length=16, default="MAESTRO 4")
    agreed = serializers.BooleanField(default=True)


class EmailCodeSerializer(serializers.Serializer):
    email = serializers.EmailField()
    purpose = serializers.ChoiceField(choices=EmailCode.Purpose.choices)


class LimitsSerializer(serializers.Serializer):
    max_hosted_missions = serializers.IntegerField(min_value=1)


class QuietRequestSerializer(serializers.Serializer):
    mission_id = serializers.UUIDField()
