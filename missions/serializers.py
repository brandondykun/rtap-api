from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from accounts.identity import normalize_callsign
from accounts.serializers import PublicUserSerializer
from subscriptions.entitlements import SHARING_STATES
from subscriptions.models import Subscription

from .models import MissionDeparture, MissionEvent, MissionInvite, MissionJoinRequest, MissionMember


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
    invited_by_callsign = serializers.CharField(
        source="invited_by.preferred_callsign", read_only=True, default=""
    )

    class Meta:
        model = MissionInvite
        fields = [
            "id",
            "mission",
            "invited_user",
            "invited_by",
            "invited_by_callsign",
            "created_at",
        ]
        read_only_fields = fields


@extend_schema_serializer(component_name="ReceivedInvite")
class ReceivedInviteSerializer(InviteSerializer):
    """An invite as its invitee sees it. Only here does the inviter's name and rank travel, so it
    never reaches a mission's phones through an invite that outlives the inviter."""

    invited_by_first_name = serializers.CharField(
        source="invited_by.first_name", read_only=True, default=""
    )
    invited_by_last_name = serializers.CharField(
        source="invited_by.last_name", read_only=True, default=""
    )
    invited_by_rank = serializers.CharField(source="invited_by.rank", read_only=True, default="")

    class Meta(InviteSerializer.Meta):
        fields = [
            *InviteSerializer.Meta.fields,
            "invited_by_first_name",
            "invited_by_last_name",
            "invited_by_rank",
        ]
        read_only_fields = fields


class JoinRequestCreateSerializer(serializers.Serializer):
    code = serializers.CharField(
        max_length=128,
        help_text="The mission's join code, from its QR or typed (any case, dashes and spaces"
        " ignored).",
    )


class JoinRequestSerializer(serializers.ModelSerializer):
    """A request I sent, with the mission's name and size."""

    mission_id = serializers.UUIDField(read_only=True)
    mission_name = serializers.CharField(source="mission.name", read_only=True)
    member_count = serializers.SerializerMethodField(help_text="Active members.")

    class Meta:
        model = MissionJoinRequest
        fields = ["id", "mission_id", "mission_name", "member_count", "state", "created_at"]
        read_only_fields = fields

    def get_member_count(self, join_request) -> int:
        return join_request.mission.members.filter(state=MissionMember.State.ACTIVE).count()


class WaitingRequestsSerializer(serializers.Serializer):
    """How many join requests wait on one mission the user can approve."""

    mission_id = serializers.UUIDField()
    count = serializers.IntegerField(min_value=1)


class MissionJoinRequestSerializer(serializers.ModelSerializer):
    """A pending request to join a mission, as its approvers see it."""

    public_id = serializers.CharField(source="user.public_id", read_only=True)
    callsign = serializers.CharField(source="user.preferred_callsign", read_only=True)
    first_name = serializers.CharField(source="user.first_name", read_only=True)
    last_name = serializers.CharField(source="user.last_name", read_only=True)
    rank = serializers.CharField(source="user.rank", read_only=True)

    class Meta:
        model = MissionJoinRequest
        fields = ["id", "public_id", "callsign", "first_name", "last_name", "rank", "created_at"]
        read_only_fields = fields


class MissionSettingsSerializer(serializers.Serializer):
    members_can_invite = serializers.BooleanField(
        help_text="Whether any member (not just the owner) can invite people and answer requests."
    )


class JoinCodeSerializer(serializers.Serializer):
    code = serializers.CharField(help_text="The code in the mission's QR (`rtap:j1:<code>`).")


class MissionSharingSerializer(serializers.Serializer):
    state = serializers.ChoiceField(
        choices=SHARING_STATES,
        help_text=(
            "`running`, or why not: `not_started` (never started), `ended` (the host ended it),"
            " `idle` (24 hours with no uploads or live connections), `lapsed` (the host's"
            " subscription or Op Pass no longer covers it)."
        ),
    )
    running = serializers.BooleanField()
    started_at = serializers.DateTimeField(allow_null=True, help_text="The latest start.")
    ended_at = serializers.DateTimeField(allow_null=True)
    runs_until = serializers.DateTimeField(
        allow_null=True,
        help_text="While running: when it stops on its own (idle, or the host's plan ending). The"
        " same value syncs with the mission.",
    )
    location_stopped_at = serializers.DateTimeField(
        allow_null=True,
        help_text="When the owner last stopped everyone's location sharing; a phone's positions"
        " are refused (409 `location_stopped`) until it sends this time as `ack_stop`. The same"
        " value syncs with the mission.",
    )
    players = serializers.IntegerField(help_text="Active members, the host included.")
    seats = serializers.IntegerField(
        allow_null=True,
        help_text="Players the host's subscription or Op Pass allows; empty when neither covers"
        " the mission.",
    )
    op_pass_expires_at = serializers.DateTimeField(
        allow_null=True, help_text="When the Op Pass used on this mission runs out."
    )
    op_pass_plan = serializers.ChoiceField(
        choices=Subscription.Plan.choices,
        allow_null=True,
        help_text="The tier of the Op Pass used on this mission, while it lasts.",
    )
    op_pass_ends_sharing = serializers.BooleanField(
        help_text="Running, and its Op Pass's end stops it: nothing else (the host's subscription)"
        " covers its players after `op_pass_expires_at`.",
    )


class MissionStartSerializer(serializers.Serializer):
    op_pass = serializers.UUIDField(
        required=False,
        allow_null=True,
        help_text="One of the host's unused Op Passes to start with; empty: the subscription, or"
        " else the smallest unused pass that fits.",
    )


class MissionAddPassSerializer(serializers.Serializer):
    op_pass = serializers.UUIDField(
        help_text="One of the host's unused Op Passes, bigger than now."
    )


class DevFillSeatsSerializer(serializers.Serializer):
    players = serializers.IntegerField(
        min_value=1, max_value=1000, help_text="Active members to end up with, the host included."
    )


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


class LeaveSerializer(serializers.Serializer):
    token = serializers.UUIDField(
        help_text="The phone's id for this departure. The departure copy's id derives from it."
    )
    keep_copy = serializers.BooleanField(
        help_text="Whether the user chose to keep a copy; the account's other phones follow it."
    )


class DepartureSerializer(serializers.Serializer):
    mission_id = serializers.UUIDField()
    token = serializers.UUIDField(help_text="Names this departure; the copy's id derives from it.")
    keep_copy = serializers.BooleanField(
        help_text="Always true unless the user left and chose not to keep a copy."
    )
    mission_name = serializers.CharField()
    reason = serializers.ChoiceField(choices=MissionDeparture.Reason.choices)
    departed_at = serializers.DateTimeField()
    pending = serializers.BooleanField(
        help_text="True while the mission still syncs to the device (copy it, then acknowledge)."
        " False for an ended membership: copy the mission if it isn't on this phone yet."
    )


class EventSerializer(serializers.ModelSerializer):
    fields = serializers.ListField(
        child=serializers.CharField(), help_text="The columns changed (empty for a delete)."
    )
    values = serializers.DictField(help_text="The new values of those columns.")

    class Meta:
        model = MissionEvent
        fields = [
            "id",
            "actor_public_id",
            "actor_callsign",
            "occurred_at",
            "received_at",
            "subject",
            "subject_id",
            "action",
            "fields",
            "values",
            "target_public_id",
            "subject_name",
            "item_kind",
            "sidc",
        ]
        read_only_fields = fields


class EventFilterSerializer(serializers.Serializer):
    since = serializers.IntegerField(
        required=False, min_value=0, help_text="Only events that occurred at or after (ms)."
    )
    after_id = serializers.IntegerField(
        required=False, min_value=0, help_text="Only events with a larger id than this."
    )
    subject_id = serializers.CharField(required=False, max_length=64)
    actor = serializers.CharField(required=False, max_length=32, help_text="A public ID.")


class SyncLimitsSerializer(serializers.Serializer):
    max_upload_bytes = serializers.IntegerField(help_text="Most bytes one upload may carry.")
    max_upload_operations = serializers.IntegerField(
        help_text="Most operations one upload may carry."
    )
    fields = serializers.DictField(
        child=serializers.DictField(child=serializers.IntegerField()),
        help_text="Per table, each text column's maximum length (characters).",
    )


class SyncTokenSerializer(serializers.Serializer):
    token = serializers.CharField(help_text="The sync pass: a JWT only PowerSync accepts.")
    expires_at = serializers.DateTimeField(
        help_text="When the pass expires (never after the subscription ends)."
    )
    endpoint = serializers.URLField(help_text="The PowerSync service to connect to.")
    limits = SyncLimitsSerializer(help_text="What one upload may hold; check before queueing.")


@extend_schema_serializer(component_name="MissionIdentityUpdate")
class MissionIdentityRequestSerializer(serializers.Serializer):
    callsign = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="The callsign for this mission only; '' goes back to the account's.",
    )
    rank = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=24,
        error_messages={"max_length": "Rank can be up to 24 characters."},
        help_text="The rank for this mission only; '' goes back to the account's.",
    )
    role = serializers.RegexField(
        r"^(1[12]\d{4})?$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "Pick a role from the list."},
        help_text=(
            "A 2525D dismounted individual entity (6 digits, 11xxxx or 12xxxx); '' is Unspecified."
        ),
    )
    leader = serializers.BooleanField(required=False, help_text="Show the leader mark.")

    def validate_callsign(self, value: str) -> str:
        try:
            return normalize_callsign(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from None


@extend_schema_serializer(component_name="MissionIdentity")
class MissionIdentitySerializer(serializers.Serializer):
    callsign = serializers.CharField(help_text="What the mission shows.")
    rank = serializers.CharField(help_text="What the mission shows.")
    mission_callsign = serializers.CharField(
        help_text="Set for this mission; '' follows the account."
    )
    mission_rank = serializers.CharField(help_text="Set for this mission; '' follows the account.")
    callsign_note = serializers.CharField(help_text="'numbered' or 'kept' when set automatically.")
    mission_role = serializers.CharField(
        help_text="Role entity for this mission; '' is Unspecified."
    )
    mission_leader = serializers.BooleanField(help_text="Whether the leader mark shows.")
