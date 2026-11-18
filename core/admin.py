"""Shared admin pieces: the base ModelAdmin every model uses, action logging and the
read-only change history."""

from django.contrib import admin
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import RangeDateTimeFilter
from unfold.decorators import display

from .models import SiteSettings

AUTO_READONLY_FIELDS = ("id", "created_at", "updated_at")


class BaseAdmin(ModelAdmin):
    """unfold styling, read-only ids and auto timestamps, consistent list defaults."""

    list_per_page = 50
    warn_unsaved_form = True
    list_filter_submit = True

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        model_fields = {f.name for f in self.model._meta.get_fields()}
        for name in AUTO_READONLY_FIELDS:
            if name in model_fields and name not in fields:
                fields.append(name)
        return fields


def log_admin_action(request, obj, message: str) -> LogEntry:
    """Record a custom admin action on obj in the admin change history."""
    return LogEntry.objects.log_actions(
        user_id=request.user.pk,
        queryset=[obj],
        action_flag=CHANGE,
        change_message=message,
        single_object=True,
    )


def redirect_after_action(request, url: str) -> HttpResponse:
    """Finish a custom action. unfold submits dialog actions with htmx, which would follow a
    plain redirect inside the modal; HX-Redirect makes the browser load the page instead."""
    if request.headers.get("HX-Request"):
        response = HttpResponse()
        response["HX-Redirect"] = url
        return response
    return HttpResponseRedirect(url)


@admin.register(LogEntry)
class LogEntryAdmin(BaseAdmin):
    list_display = ("action_time", "user", "action_label", "object_link", "message")
    list_filter = (
        "action_flag",
        "content_type",
        ("action_time", RangeDateTimeFilter),
    )
    search_fields = ("object_repr", "object_id", "change_message", "user__email")
    date_hierarchy = "action_time"
    list_select_related = ("user", "content_type")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @display(
        description="Action",
        label={"Added": "success", "Changed": "info", "Deleted": "danger"},
    )
    def action_label(self, obj):
        return {ADDITION: "Added", CHANGE: "Changed", DELETION: "Deleted"}.get(obj.action_flag)

    @display(description="Object")
    def object_link(self, obj):
        if obj.action_flag != DELETION and obj.content_type_id:
            try:
                url = reverse(
                    f"admin:{obj.content_type.app_label}_{obj.content_type.model}_change",
                    args=[obj.object_id],
                )
            except NoReverseMatch:
                url = None
            if url:
                return format_html('<a href="{}">{}</a>', url, obj.object_repr)
        return obj.object_repr

    @display(description="Message")
    def message(self, obj):
        return obj.get_change_message()


@admin.register(SiteSettings)
class SiteSettingsAdmin(BaseAdmin):
    """The single settings row: edit it, never add a second or delete it."""

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
