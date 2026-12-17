from rest_framework import serializers


class CreateMissionSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=100)
    start = serializers.BooleanField(default=False)
