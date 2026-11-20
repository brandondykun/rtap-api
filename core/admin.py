"""Shared admin pieces: the base ModelAdmin every model uses, action logging and the
read-only change history."""

from django.contrib import admin, messages
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.admin.options import ActionLocation
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import RangeDateTimeFilter
from unfold.decorators import action, display
from unfold.enums import ActionVariant

from .models import LegalDocument, SiteSettings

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


@admin.register(LegalDocument)
class LegalDocumentAdmin(BaseAdmin):
    """Drafts are editable and deletable. Publishing makes a version read-only for good: to
    change the text, add a new version with a later date."""

    list_display = ("kind", "version", "title", "status_badge", "published_at")
    list_filter = ("kind",)
    search_fields = ("title", "body")
    fields = ("kind", "version", "title", "body", "published_at", "created_at")
    readonly_fields = ("published_at",)
    actions_detail = ("publish",)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.is_published:
            fields.extend(f for f in self.fields if f not in fields)
        return fields

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_published:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request, action_location=ActionLocation.CHANGE_LIST):
        # Bulk delete would take published versions with it; drafts are deleted one at a time.
        actions = super().get_actions(request, action_location=action_location)
        actions.pop("delete_selected", None)
        return actions

    def has_publish_permission(self, request, object_id=None):
        if not self.has_change_permission(request):
            return False
        if object_id is None:
            return True
        document = LegalDocument.objects.filter(pk=object_id).first()
        return document is not None and not document.is_published

    @display(description="Status", label={"Published": "success", "Draft": "warning"})
    def status_badge(self, obj):
        return "Published" if obj.is_published else "Draft"

    @action(
        description="Publish",
        icon="publish",
        variant=ActionVariant.PRIMARY,
        permissions=["publish"],
        url_path="publish",
        dialog={
            "title": "Publish",
            "description": "Make this the current version. It can never be edited or deleted"
            " afterwards. Its date must be later than the current version's.",
            "form_submit_text": "Publish",
        },
    )
    def publish(self, request, form, object_id):
        document = LegalDocument.objects.get(pk=object_id)
        try:
            document.publish()
        except ValidationError as error:
            self.message_user(request, " ".join(error.messages), messages.ERROR)
        else:
            log_admin_action(request, document, "Published")
            self.message_user(request, f"Published: {document}", messages.SUCCESS)
        return redirect_after_action(
            request, reverse("admin:core_legaldocument_change", args=[document.pk])
        )
