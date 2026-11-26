"""Admin for missions, uploads and sharing.

Shared data is only ever changed through the upload endpoint, so the admin cannot add, change or
delete any of it. The one thing staff do here is mark refused uploads and set-aside operations
as resolved. Nothing in this app is deletable from the admin: the never-lose-data rule.
"""

import json
from datetime import datetime

from django.contrib import admin, messages
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from unfold.admin import TabularInline
from unfold.contrib.filters.admin import RadioFilter, RangeDateTimeFilter
from unfold.decorators import action, display

from accounts.admin import YesNoFilter
from core.admin import BaseAdmin, log_admin_action

from .models import (
    DeletedRow,
    MapItem,
    MapItemOverlay,
    MapItemOverlayAlias,
    Mission,
    MissionDeparture,
    MissionEvent,
    MissionInvite,
    MissionJoinRequest,
    MissionMember,
    Overlay,
    RefusedUpload,
    SetAsideOperation,
)

RECENT_EVENTS = 50


def pretty_json(value) -> str:
    """Indented JSON for a parsed value or a JSON string; anything else is shown as stored."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    return json.dumps(value, indent=2, ensure_ascii=False)


def pre(text: str):
    return format_html(
        '<pre class="whitespace-pre-wrap break-all font-mono text-sm">{}</pre>', text
    )


class ReadOnlyAdmin(BaseAdmin):
    """No add, change or delete. Deleting is allowed only on the way through an account
    deletion (accounts/), whose confirmation page checks every related model."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        match = request.resolver_match
        return bool(match and match.url_name and match.url_name.startswith("accounts_user_"))


class ReadOnlyInline(TabularInline):
    extra = 0
    tab = True
    per_page = 20
    can_delete = False
    show_change_link = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# Filters


class MissionStateFilter(RadioFilter):
    title = "state"
    parameter_name = "state"

    def lookups(self, request, model_admin):
        return (("active", "Active"), ("deleted", "Deleted"))

    def queryset(self, request, queryset):
        if self.value() == "active":
            return queryset.filter(deleted_at__isnull=True)
        if self.value() == "deleted":
            return queryset.filter(deleted_at__isnull=False)
        return queryset


class MemberStateFilter(RadioFilter):
    title = "state"
    parameter_name = "state"

    def lookups(self, request, model_admin):
        return MissionMember.State.choices

    def queryset(self, request, queryset):
        if self.value() in MissionMember.State.values:
            return queryset.filter(state=self.value())
        return queryset


class ResolvedFilter(YesNoFilter):
    title = "resolved"
    parameter_name = "resolved"

    def yes_q(self):
        return Q(resolved_at__isnull=False)


# Mission inlines


class MemberInline(ReadOnlyInline):
    model = MissionMember
    verbose_name_plural = "Members"
    fields = ("user", "joined_at")
    readonly_fields = fields

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(state=MissionMember.State.ACTIVE)
            .order_by("joined_at")
        )


class DepartureInline(ReadOnlyInline):
    model = MissionMember
    verbose_name_plural = "Waiting departures"
    fields = ("user", "departure_reason", "departed_at")
    readonly_fields = fields

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(state=MissionMember.State.DEPARTING)
            .order_by("departed_at")
        )


class InviteInline(ReadOnlyInline):
    model = MissionInvite
    verbose_name_plural = "Pending invites"
    fields = ("invited_user", "invited_by", "created_at")
    readonly_fields = fields
    ordering = ("created_at",)


class JoinRequestInline(ReadOnlyInline):
    model = MissionJoinRequest
    verbose_name_plural = "Join requests"
    fields = ("user", "state", "created_at")
    readonly_fields = fields
    ordering = ("created_at",)


class ItemInline(ReadOnlyInline):
    model = MapItem
    verbose_name_plural = "Map items"
    fields = ("kind", "name", "sidc", "updated_by", "updated_at")
    readonly_fields = fields
    ordering = ("created_at", "id")


# Admins


@admin.register(Mission)
class MissionAdmin(ReadOnlyAdmin):
    list_display = (
        "name",
        "owner",
        "state_badge",
        "member_count",
        "item_count",
        "created_at_display",
    )
    search_fields = ("name", "owner__email", "owner__public_id")
    search_help_text = "Name, owner email or owner public ID"
    list_filter = (MissionStateFilter,)
    ordering = ("-created_at",)
    list_select_related = ("owner",)
    inlines = (MemberInline, DepartureInline, InviteInline, JoinRequestInline, ItemInline)
    fields = (
        "id",
        "name",
        "owner",
        "state_badge",
        "deleted_at",
        "created_by",
        "created_at_display",
        "recent_events",
    )
    readonly_fields = fields

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                _members=Count(
                    "members", filter=Q(members__state=MissionMember.State.ACTIVE), distinct=True
                ),
                _items=Count("items", distinct=True),
            )
        )

    def get_inlines(self, request, obj):
        return self.inlines if obj is not None else ()

    def get_search_results(self, request, queryset, search_term):
        # Public IDs are stored as XXXX-XXXX; also match a pasted ID without the dash.
        term = search_term.strip().upper().replace("-", "")
        results, may_have_duplicates = super().get_search_results(request, queryset, search_term)
        if len(term) == 8 and term.isalnum():
            results |= queryset.filter(owner__public_id=f"{term[:4]}-{term[4:]}")
        return results, may_have_duplicates

    @display(description="State", label={"Active": "success", "Deleted": "danger"})
    def state_badge(self, obj):
        return "Deleted" if obj.deleted_at else "Active"

    @display(description="Members", ordering="_members")
    def member_count(self, obj):
        return getattr(obj, "_members", None) or obj.members.filter(state="active").count()

    @display(description="Items", ordering="_items")
    def item_count(self, obj):
        return getattr(obj, "_items", None) or obj.items.count()

    @display(description="Created", ordering="created_at")
    def created_at_display(self, obj):
        return _ms(obj.created_at)

    @display(description=f"Recent events (latest {RECENT_EVENTS})")
    def recent_events(self, obj):
        events = obj.events.order_by("-id")[:RECENT_EVENTS]
        if not events:
            return "-"
        rows = format_html_join(
            "",
            "<tr><td>{}</td><td>{}</td><td>{} {}</td><td>{}</td><td>{}</td></tr>",
            (
                (
                    _ms(e.occurred_at),
                    e.actor_public_id,
                    e.subject,
                    e.action,
                    e.subject_name or e.subject_id,
                    e.target_public_id,
                )
                for e in events
            ),
        )
        return format_html(
            '<table class="w-full text-sm"><thead><tr><th>When</th><th>Actor</th><th>Event</th>'
            "<th>Subject</th><th>Target</th></tr></thead><tbody>{}</tbody></table>",
            rows,
        )


@admin.register(MissionMember)
class MissionMemberAdmin(ReadOnlyAdmin):
    list_display = ("user", "mission", "state", "departure_reason", "departed_at", "joined_at")
    list_filter = (MemberStateFilter,)
    search_fields = ("user__email", "user__public_id", "mission__name")
    ordering = ("departed_at", "-joined_at")
    list_select_related = ("user", "mission")


@admin.register(MissionInvite)
class MissionInviteAdmin(ReadOnlyAdmin):
    list_display = ("invited_user", "mission", "invited_by", "created_at")
    search_fields = ("invited_user__email", "invited_user__public_id", "mission__name")
    ordering = ("-created_at",)
    list_select_related = ("invited_user", "invited_by", "mission")


@admin.register(MissionJoinRequest)
class MissionJoinRequestAdmin(ReadOnlyAdmin):
    list_display = ("user", "mission", "state", "created_at", "answered_by", "answered_at")
    search_fields = ("user__email", "user__public_id", "mission__name")
    ordering = ("-created_at",)
    list_select_related = ("user", "mission", "answered_by")


@admin.register(MissionDeparture)
class MissionDepartureAdmin(ReadOnlyAdmin):
    list_display = ("user", "mission", "reason", "at")
    search_fields = ("user__email", "user__public_id", "mission__name")
    ordering = ("-at",)
    list_select_related = ("user", "mission")


@admin.register(MapItem)
class MapItemAdmin(ReadOnlyAdmin):
    list_display = ("name", "kind", "mission", "created_by", "updated_by")
    search_fields = ("name", "mission__name", "created_by", "updated_by")
    list_filter = ("kind",)
    list_select_related = ("mission",)


@admin.register(Overlay)
class OverlayAdmin(ReadOnlyAdmin):
    list_display = ("name", "mission", "sort_order", "created_by")
    search_fields = ("name", "mission__name")
    list_select_related = ("mission",)


@admin.register(MapItemOverlay)
class MapItemOverlayAdmin(ReadOnlyAdmin):
    list_display = ("map_item", "overlay", "mission")
    search_fields = ("mission__name", "overlay__name")
    list_select_related = ("map_item", "overlay", "mission")


@admin.register(MapItemOverlayAlias)
class MapItemOverlayAliasAdmin(ReadOnlyAdmin):
    list_display = ("id", "link")
    search_fields = ("id", "link__id")
    list_select_related = ("link",)


@admin.register(DeletedRow)
class DeletedRowAdmin(ReadOnlyAdmin):
    list_display = ("id", "table", "mission_id", "deleted_at")
    list_filter = ("table",)
    search_fields = ("id", "mission_id")
    ordering = ("-deleted_at",)


@admin.register(MissionEvent)
class MissionEventAdmin(ReadOnlyAdmin):
    list_display = ("id", "mission", "subject", "action", "actor_public_id", "received_at")
    list_filter = ("subject", "action", ("received_at", RangeDateTimeFilter))
    search_fields = ("mission__name", "actor_public_id", "subject_id", "subject_name")
    ordering = ("-id",)
    list_select_related = ("mission",)


class ResolvableAdmin(ReadOnlyAdmin):
    """Stored uploads: read-only, with a mark resolved / unresolved action."""

    list_filter = (ResolvedFilter, ("received_at", RangeDateTimeFilter))
    ordering = ("-received_at",)
    list_select_related = ("user",)
    actions = ("mark_resolved", "mark_unresolved")

    def has_resolve_permission(self, request):
        """Resolving changes stored data, so it needs the model's change permission even
        though the pages themselves stay read-only."""
        opts = self.model._meta
        return request.user.has_perm(f"{opts.app_label}.change_{opts.model_name}")

    @display(description="Resolved", ordering="resolved_at", boolean=True)
    def is_resolved(self, obj):
        return obj.resolved_at is not None

    def _set_resolved(self, request, queryset, resolved):
        changed = 0
        for obj in queryset.filter(resolved_at__isnull=resolved):
            obj.resolved_at = timezone.now() if resolved else None
            obj.save(update_fields=["resolved_at"])
            word = "Marked resolved" if resolved else "Marked unresolved"
            log_admin_action(request, obj, word)
            changed += 1
        self.message_user(
            request,
            f"{changed} marked {'resolved' if resolved else 'unresolved'}.",
            messages.SUCCESS,
        )
        return HttpResponseRedirect(request.get_full_path())

    @action(description="Mark resolved", permissions=["resolve"])
    def mark_resolved(self, request, queryset):
        return self._set_resolved(request, queryset, True)

    @action(description="Mark unresolved", permissions=["resolve"])
    def mark_unresolved(self, request, queryset):
        return self._set_resolved(request, queryset, False)


@admin.register(RefusedUpload)
class RefusedUploadAdmin(ResolvableAdmin):
    list_display = ("received_at", "user", "code", "index", "is_resolved")
    search_fields = ("user__email", "user__public_id", "code", "detail")
    fields = (
        "id",
        "user",
        "received_at",
        "code",
        "index",
        "detail",
        "pretty_body",
        "resolved_at",
    )
    readonly_fields = fields

    @display(description="Body")
    def pretty_body(self, obj):
        return pre(pretty_json(obj.body))


@admin.register(SetAsideOperation)
class SetAsideOperationAdmin(ResolvableAdmin):
    list_display = ("received_at", "user", "reason", "mission_id", "is_resolved")
    search_fields = ("user__email", "user__public_id", "reason", "mission_id")
    fields = (
        "id",
        "user",
        "received_at",
        "batch_id",
        "mission_id",
        "reason",
        "pretty_operation",
        "resolved_at",
    )
    readonly_fields = fields

    @display(description="Operation")
    def pretty_operation(self, obj):
        return pre(pretty_json(obj.operation))


def _ms(value):
    """A client millisecond time as local date and time."""
    when = datetime.fromtimestamp(value / 1000, tz=timezone.get_current_timezone())
    return when.strftime("%Y-%m-%d %H:%M:%S")
