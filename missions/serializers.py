from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from accounts.serializers import PublicUserSerializer

from .models import MissionInvite, MissionMember


class InviteCreateSerializer(serializers.Serializer):
    public_id = serializers.CharField(max_length=32, help_text="The invitee's public ID.")


@extend_schema_serializer(component_name="InviteMission")
class InviteMissionSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    member_count = serializers.SerializerMethodField(help_text="Active members.")

    def get_member_count(self, mission) -> int:
        return mission.members.filter(state=MissionMember.State.ACTIVE).count()


class InviteSerializer(serializers.ModelSerializer):
    mission = InviteMissionSerializer(read_only=True)
    invited_user = PublicUserSerializer(read_only=True)
    invited_by = PublicUserSerializer(read_only=True)

    class Meta:
        model = MissionInvite
        fields = ["id", "mission", "invited_user", "invited_by", "created_at"]
        read_only_fields = fields


class InviteAcceptedSerializer(serializers.Serializer):
    mission_id = serializers.UUIDField()


class MemberSerializer(serializers.Serializer):
    public_id = serializers.CharField()
    preferred_callsign = serializers.CharField()
    joined_at = serializers.DateTimeField()
    is_owner = serializers.BooleanField()


class RemoveMemberSerializer(serializers.Serializer):
    force = serializers.BooleanField(
        default=False,
        help_text="Delete the membership at once instead of letting the device copy the mission.",
    )


class DepartureSerializer(serializers.Serializer):
    mission_id = serializers.UUIDField()
    mission_name = serializers.CharField()
    reason = serializers.ChoiceField(choices=MissionMember.Reason.choices)
    departed_at = serializers.DateTimeField()
