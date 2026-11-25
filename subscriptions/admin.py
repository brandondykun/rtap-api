"""Admin for subscriptions. Staff grant or end subscriptions here (source "admin")."""

from django.contrib import admin
from django.db.models import Q
from django.utils import timezone
from unfold.decorators import display

from accounts.admin import YesNoFilter
from core.admin import BaseAdmin

from .models import Subscription


class ActiveFilter(YesNoFilter):
    title = "active"
    parameter_name = "active"

    def yes_q(self):
        now = timezone.now()
        return Q(starts_at__lte=now, expires_at__gt=now)


@admin.register(Subscription)
class SubscriptionAdmin(BaseAdmin):
    list_display = (
        "user_email",
        "user_public_id",
        "plan",
        "source",
        "starts_at",
        "expires_at",
        "active",
    )
    list_filter = ("source", ActiveFilter)
    search_fields = ("user__email", "user__public_id")
    search_help_text = "User email or public ID"
    ordering = ("-expires_at",)
    list_select_related = ("user",)
    autocomplete_fields = ("user",)

    @display(description="User", ordering="user__email")
    def user_email(self, obj):
        return obj.user.email

    @display(description="Public ID", ordering="user__public_id")
    def user_public_id(self, obj):
        return obj.user.public_id

    @display(description="Active", boolean=True)
    def active(self, obj):
        return obj.starts_at <= timezone.now() < obj.expires_at
