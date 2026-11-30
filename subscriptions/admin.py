"""Admin for subscriptions. Staff give free access here (source "admin"): any tier, from one
month to for good, or a free Op Pass."""

import calendar
from datetime import datetime

from django import forms
from django.contrib import admin, messages
from django.db.models import Q
from django.utils import timezone
from unfold.decorators import action, display
from unfold.widgets import UnfoldAdminSelectWidget

from accounts.admin import YesNoFilter
from core.admin import BaseAdmin
from missions.sharing import host_cover_changed

from .models import StoreEvent, Subscription
from .revenuecat import RevenueCatError
from .store import process_event

LIFETIME = "lifetime"
LENGTHS = [
    ("1", "1 month"),
    ("3", "3 months"),
    ("6", "6 months"),
    ("12", "12 months"),
    (LIFETIME, "Lifetime (never ends)"),
]


def add_months(when: datetime, months: int) -> datetime:
    """The same day and time `months` later, on the month's last day when it is shorter."""
    month_index = when.month - 1 + months
    year, month = when.year + month_index // 12, month_index % 12 + 1
    day = min(when.day, calendar.monthrange(year, month)[1])
    return when.replace(year=year, month=month, day=day)


def is_active(sub: Subscription, now: datetime) -> bool:
    return sub.starts_at <= now and (sub.expires_at is None or now < sub.expires_at)


class ActiveFilter(YesNoFilter):
    title = "active"
    parameter_name = "active"

    def yes_q(self):
        now = timezone.now()
        return Q(starts_at__lte=now) & (Q(expires_at__isnull=True) | Q(expires_at__gt=now))


class GrantForm(forms.ModelForm):
    """Adding a row: who, which tier, and how long. It starts now."""

    length = forms.ChoiceField(
        choices=LENGTHS,
        initial="1",
        widget=UnfoldAdminSelectWidget,
        help_text="From now. Ignored for an Op Pass, whose clock starts when it is used.",
    )

    class Meta:
        model = Subscription
        fields = ("user", "plan", "kind", "length", "note")

    def save(self, commit=True):
        grant = super().save(commit=False)
        now = timezone.now()
        grant.source = Subscription.Source.ADMIN
        grant.starts_at = now
        length = self.cleaned_data["length"]
        if grant.kind == Subscription.Kind.OP_PASS or length == LIFETIME:
            grant.expires_at = None
        else:
            grant.expires_at = add_months(now, int(length))
        if commit:
            grant.save()
        return grant


@admin.register(Subscription)
class SubscriptionAdmin(BaseAdmin):
    list_display = (
        "user_email",
        "user_public_id",
        "plan",
        "kind",
        "source",
        "starts_at",
        "expires_at",
        "active",
    )
    list_filter = ("plan", "kind", "source", ActiveFilter)
    search_fields = ("user__email", "user__public_id")
    search_help_text = "User email or public ID"
    ordering = ("-created_at",)
    list_select_related = ("user",)
    autocomplete_fields = ("user",)
    actions = ("end_now_selected",)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj is not None and obj.from_store:
            # Mirrored from RevenueCat: the next event would overwrite a change made here.
            return [f.name for f in Subscription._meta.fields]
        return [*fields, "store_product_id", "store_ref", "store_transaction_id"]

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = GrantForm
        return super().get_form(request, obj, **kwargs)

    def get_fields(self, request, obj=None):
        if obj is None:
            return GrantForm.Meta.fields
        return super().get_fields(request, obj)

    @action(description="End selected now", permissions=["change"])
    def end_now_selected(self, request, queryset):
        now = timezone.now()
        ended = queryset.filter(kind=Subscription.Kind.SUBSCRIPTION, starts_at__lte=now).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now)
        )
        hosts = set(ended.values_list("user_id", flat=True))
        count = ended.update(expires_at=now)
        # A bulk update sends no signals: their running missions' end time follows here.
        for host_id in hosts:
            host_cover_changed(host_id)
        self.message_user(request, f"Ended {count} subscription(s).", messages.SUCCESS)

    @display(description="User", ordering="user__email")
    def user_email(self, obj):
        return obj.user.email

    @display(description="Public ID", ordering="user__public_id")
    def user_public_id(self, obj):
        return obj.user.public_id

    @display(description="Active", boolean=True)
    def active(self, obj):
        return is_active(obj, timezone.now())


@admin.register(StoreEvent)
class StoreEventAdmin(BaseAdmin):
    """RevenueCat webhook events as received. Read-only; "Process again" fetches the customers it
    names once more (after fixing a missing API key, say)."""

    list_display = ("received_at", "type", "environment", "app_user_id", "processed", "error")
    list_filter = ("type", "environment")
    search_fields = ("id", "app_user_id")
    search_help_text = "Event id or RevenueCat app user id (the user's public ID)"
    ordering = ("-received_at",)
    actions = ("process_again",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @action(description="Process again", permissions=["view"])
    def process_again(self, request, queryset):
        done, failed = 0, 0
        for event in queryset:
            try:
                process_event(event.payload, again=True)
                done += 1
            except RevenueCatError:
                failed += 1
        level = messages.WARNING if failed else messages.SUCCESS
        self.message_user(request, f"Processed {done}; {failed} failed (see Error).", level)

    @display(description="Processed", boolean=True)
    def processed(self, obj):
        return obj.processed_at is not None
