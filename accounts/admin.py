"""Admin for accounts: users with one-click fixes, sessions, email codes and retired IDs.

Every custom action calls the account services (lifecycle, sessions, codes, emails) and writes
to the admin change history through core.admin.log_admin_action.
"""

import dataclasses
from datetime import timedelta

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.options import ActionLocation
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import StackedInline, TabularInline
from unfold.contrib.filters.admin import RadioFilter, RangeDateFilter, RangeDateTimeFilter
from unfold.decorators import action, display
from unfold.enums import ActionVariant
from unfold.forms import AdminPasswordChangeForm

from core.admin import BaseAdmin, log_admin_action, redirect_after_action
from subscriptions.models import STORE_SOURCES, Subscription

from . import codes, emails, lifecycle, sessions
from .admin_forms import UserChangeForm, UserCreationForm
from .models import EmailCode, RetiredPublicId, Session, TermsAcceptance, User

admin.site.unregister(Group)

ADMIN_REASON = Session.RevokeReason.ADMIN


def _live_cutoff():
    return timezone.now() - timedelta(days=settings.AUTH_REFRESH_INACTIVITY_DAYS)


def live_session_q() -> Q:
    """Database version of Session.is_live."""
    return Q(revoked_at__isnull=True, last_refreshed_at__gte=_live_cutoff())


class YesNoFilter(RadioFilter):
    def lookups(self, request, model_admin):
        return (("yes", "Yes"), ("no", "No"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(self.yes_q())
        if self.value() == "no":
            return queryset.exclude(self.yes_q())
        return queryset


class EmailConfirmedFilter(YesNoFilter):
    title = "email confirmed"
    parameter_name = "email_confirmed"

    def yes_q(self):
        return Q(email_confirmed_at__isnull=False)


class PendingDeletionFilter(YesNoFilter):
    title = "scheduled for deletion"
    parameter_name = "pending_deletion"

    def yes_q(self):
        return Q(deletion_requested_at__isnull=False)


class LiveSessionFilter(YesNoFilter):
    title = "live"
    parameter_name = "live"

    def yes_q(self):
        return live_session_q()


# User inlines


class SessionInline(TabularInline):
    model = Session
    tab = True
    verbose_name_plural = "Sessions"
    fields = (
        "device_label",
        "live_badge",
        "created_at",
        "last_refreshed_at",
        "generation",
        "revoked_at",
        "revoke_reason",
    )
    readonly_fields = fields
    extra = 0
    per_page = 20
    show_change_link = True
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @display(description="Status", label={"Live": "success", "Ended": "danger"})
    def live_badge(self, obj):
        return "Live" if obj.is_live else "Ended"


class EmailCodeInline(TabularInline):
    model = EmailCode
    tab = True
    verbose_name_plural = "Email codes"
    fields = ("purpose", "created_at", "expires_at", "attempts", "used_at")
    readonly_fields = fields
    extra = 0
    per_page = 20
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class TermsAcceptanceInline(TabularInline):
    model = TermsAcceptance
    tab = True
    verbose_name_plural = "Terms and Privacy Policy agreed to"
    fields = ("accepted_at", "terms", "privacy")
    readonly_fields = fields
    extra = 0
    per_page = 20
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


SUBSCRIPTION_FIELDS = ("plan", "kind", "source", "starts_at", "expires_at", "note")
GRANT_SOURCES = (Subscription.Source.ADMIN, Subscription.Source.DEV)


class SubscriptionInline(StackedInline):
    """Free access given here (and dev test grants): editable cards, closed to a title (access,
    status icon, date) until clicked. Stacked, not a table: six inputs on one line were too
    narrow to read. New access comes from the grant form (linked above the cards), which picks
    the dates; a blank card here would open closed and ask for them by hand."""

    model = Subscription
    tab = True
    verbose_name = "Free access"
    verbose_name_plural = "Free access"
    fields = SUBSCRIPTION_FIELDS
    ordering = ("-created_at",)
    extra = 0
    per_page = 20
    collapsible = True
    template_before = "admin/accounts/user/free_access_help.html"

    def has_add_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(source__in=STORE_SOURCES)

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "source":
            kwargs["choices"] = [c for c in Subscription.Source.choices if c[0] in GRANT_SOURCES]
            kwargs["initial"] = Subscription.Source.ADMIN
        return super().formfield_for_choice_field(db_field, request, **kwargs)


class StorePurchaseInline(StackedInline):
    """App Store and Google Play purchases, as RevenueCat last reported them: read-only, since the
    next report for this customer rewrites them (a change made here wouldn't last)."""

    model = Subscription
    tab = True
    verbose_name = "Store purchase"
    verbose_name_plural = "Store purchases"
    fields = (*SUBSCRIPTION_FIELDS[:-1], "store_product_id")
    readonly_fields = fields
    ordering = ("-created_at",)
    extra = 0
    per_page = 20
    can_delete = False
    collapsible = True
    template_before = "admin/accounts/user/store_purchases_help.html"

    def get_queryset(self, request):
        return super().get_queryset(request).filter(source__in=STORE_SOURCES)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# Users


def _confirm_dialog(title, description):
    return {"title": title, "description": description, "form_submit_text": title}


@admin.register(User)
class UserAdmin(BaseAdmin, BaseUserAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm

    list_display = (
        "email",
        "public_id",
        "preferred_callsign",
        "confirmed_badge",
        "status_badge",
        "last_login",
        "date_joined",
    )
    list_display_links = ("email",)
    search_fields = (
        "email",
        "public_id",
        "preferred_callsign",
        "first_name",
        "last_name",
        "rank",
    )
    search_help_text = "Email, public ID (with or without the dash), callsign, name or rank"
    list_filter = (
        EmailConfirmedFilter,
        "is_active",
        PendingDeletionFilter,
        "is_staff",
        ("date_joined", RangeDateFilter),
    )
    ordering = ("-date_joined",)
    filter_horizontal = ("groups", "user_permissions")
    inlines = (
        SubscriptionInline,
        StorePurchaseInline,
        SessionInline,
        EmailCodeInline,
        TermsAcceptanceInline,
    )

    readonly_fields = (
        "public_id",
        "last_login",
        "deletion_requested_at",
        "deletion_due_at",
        "sessions_summary",
    )
    fieldsets = (
        (
            "Account",
            {
                "classes": ["tab"],
                "fields": (
                    "email",
                    "public_id",
                    "preferred_callsign",
                    "first_name",
                    "last_name",
                    "rank",
                    "email_confirmed_at",
                    "date_joined",
                ),
            },
        ),
        (
            "Security",
            {
                "classes": ["tab"],
                "fields": (
                    "password",
                    "sessions_summary",
                    "last_login",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (
            "Codes",
            {
                "classes": ["tab"],
                "fields": ("codes_summary",),
            },
        ),
        (
            "Deletion",
            {
                "classes": ["tab"],
                "fields": ("deletion_requested_at", "deletion_due_at"),
            },
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2", "is_staff", "is_superuser"),
            },
        ),
    )

    actions = (
        "confirm_email_selected",
        "end_sessions_selected",
        "deactivate_selected",
        "reactivate_selected",
        "restore_selected",
    )
    actions_row = ("end_sessions",)
    actions_detail = (
        {
            "title": "Email",
            "icon": "mail",
            "items": ("confirm_email", "resend_confirmation", "send_password_reset"),
        },
        "end_sessions",
        "deactivate",
        "reactivate",
        "restore",
        "schedule_deletion",
        "delete_now",
    )

    def get_inlines(self, request, obj):
        return self.inlines if obj is not None else ()

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("codes_summary")
        return fields

    def get_search_results(self, request, queryset, search_term):
        # Public IDs are stored as XXXX-XXXX; also match a pasted ID without the dash.
        term = search_term.strip().upper().replace("-", "")
        results, may_have_duplicates = super().get_search_results(request, queryset, search_term)
        if len(term) == 8 and term.isalnum():
            results |= queryset.filter(public_id=f"{term[:4]}-{term[4:]}")
        return results, may_have_duplicates

    # Columns and read-only fields

    @display(
        description="Email",
        label={"Confirmed": "success", "Unconfirmed": "warning"},
        ordering="email_confirmed_at",
    )
    def confirmed_badge(self, obj):
        return "Confirmed" if obj.email_confirmed else "Unconfirmed"

    @display(
        description="Status",
        label={"Active": "info", "Deactivated": "danger", "Deleting": "warning"},
    )
    def status_badge(self, obj):
        if not obj.is_active:
            return "Deactivated"
        if obj.pending_deletion:
            return "Deleting"
        return "Active"

    @display(description="Sessions")
    def sessions_summary(self, obj):
        if obj is None or obj.pk is None:
            return "-"
        counts = obj.sessions.aggregate(
            total=Count("pk"), live=Count("pk", filter=live_session_q())
        )
        url = reverse("admin:accounts_session_changelist")
        return format_html(
            '{} live of {} &middot; <a href="{}?user__id__exact={}" '
            'class="text-primary-600 dark:text-primary-500">open sessions</a>',
            counts["live"],
            counts["total"],
            url,
            obj.pk,
        )

    @display(description="Email codes")
    def codes_summary(self, obj):
        if obj is None or obj.pk is None:
            return "-"
        unused = obj.email_codes.filter(used_at__isnull=True, expires_at__gt=timezone.now())
        url = reverse("admin:accounts_emailcode_changelist")
        return format_html(
            '{} unexpired unused, {} sent in total &middot; <a href="{}?user__id__exact={}" '
            'class="text-primary-600 dark:text-primary-500">open codes</a>. '
            "Codes are stored hashed; use the Email actions above to send a new one.",
            unused.count(),
            obj.email_codes.count(),
            url,
            obj.pk,
        )

    # Saving and deleting go through the account services.

    def save_model(self, request, obj, form, change):
        turned_off = change and "is_active" in form.changed_data and not obj.is_active
        super().save_model(request, obj, form, change)
        if turned_off:
            lifecycle.deactivate(obj)

    def has_delete_permission(self, request, obj=None):
        """No admin deletes their own account (as with "Delete now" and deactivate)."""
        if obj is not None and obj.pk == request.user.pk:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request, action_location=ActionLocation.CHANGE_LIST):
        actions = super().get_actions(request, action_location=action_location)
        if "delete_selected" in actions:
            action = actions["delete_selected"]
            actions["delete_selected"] = dataclasses.replace(
                action, func=self._delete_selected_except_self(action.func)
            )
        return actions

    def _delete_selected_except_self(self, delete_selected):
        def delete_selected_except_self(modeladmin, request, queryset):
            own = queryset.filter(pk=request.user.pk)
            if own.exists():
                self.message_user(
                    request,
                    f"Skipped your own account ({request.user.email}).",
                    messages.WARNING,
                )
                queryset = queryset.exclude(pk=request.user.pk)
                if not queryset.exists():
                    return None
            return delete_selected(modeladmin, request, queryset)

        delete_selected_except_self.allowed_permissions = delete_selected.allowed_permissions
        return delete_selected_except_self

    def get_deleted_objects(self, objs, request):
        """Deleting an account takes its sessions, codes and the rest with it (lifecycle.purge).
        Those are read-only in their own admins, which would otherwise block the delete even for
        a superuser: the permission to delete the account is the one that counts."""
        deleted, counts, _perms_needed, protected = super().get_deleted_objects(objs, request)
        return deleted, counts, set(), protected

    def delete_model(self, request, obj):
        lifecycle.purge(obj)

    def delete_queryset(self, request, queryset):
        for user in queryset:
            lifecycle.purge(user)

    def user_change_password(self, request, id, form_url=""):
        """A password set by an admin signs the user out everywhere, like a reset does."""
        response = super().user_change_password(request, id, form_url)
        if request.method == "POST" and response.status_code == 302:
            user = self.get_object(request, id)
            sessions.revoke_all(user, ADMIN_REASON)
            log_admin_action(request, user, "Ended all sessions after a password change")
        return response

    # Action plumbing

    def _target(self, request, object_id) -> User | None:
        """The user a detail action is about, cached per request (permission checks reuse it)."""
        cache = request.__dict__.setdefault("_admin_users", {})
        if object_id not in cache:
            cache[object_id] = self.get_object(request, object_id)
        return cache[object_id]

    def _can(self, request, object_id, test) -> bool:
        if not self.has_change_permission(request):
            return False
        if object_id is None:
            return True
        user = self._target(request, object_id)
        return user is not None and test(user)

    def _done(self, request, user, message):
        """Log, tell the admin, and go back to the user page (a full reload from a dialog)."""
        log_admin_action(request, user, message)
        self.message_user(request, f"{message}: {user.email}", messages.SUCCESS)
        return redirect_after_action(request, reverse("admin:accounts_user_change", args=[user.pk]))

    def _send_failed(self, request, user):
        self.message_user(
            request, f"Could not send the email to {user.email}. Check the logs.", messages.ERROR
        )
        return redirect_after_action(request, reverse("admin:accounts_user_change", args=[user.pk]))

    def _bulk(self, request, queryset, apply, message, skip_self=False):
        done = 0
        for user in queryset:
            if skip_self and user.pk == request.user.pk:
                self.message_user(
                    request, f"Skipped your own account ({user.email}).", messages.WARNING
                )
                continue
            apply(user)
            log_admin_action(request, user, message)
            done += 1
        self.message_user(request, f"{message}: {done} user(s).", messages.SUCCESS)

    # Per-action permission checks also hide actions that don't apply to this user.

    def has_confirm_email_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: not u.email_confirmed)

    def has_resend_confirmation_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: not u.email_confirmed)

    def has_send_password_reset_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: u.is_active)

    def has_end_sessions_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: True)

    def has_deactivate_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: u.is_active and u.pk != request.user.pk)

    def has_reactivate_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: not u.is_active)

    def has_restore_permission(self, request, object_id=None):
        return self._can(request, object_id, lambda u: u.pending_deletion)

    def has_schedule_deletion_permission(self, request, object_id=None):
        return self.has_delete_permission(request) and self._can(
            request, object_id, lambda u: not u.pending_deletion and u.pk != request.user.pk
        )

    def has_delete_now_permission(self, request, object_id=None):
        if not self.has_delete_permission(request):
            return False
        if object_id is None:
            return True
        user = self._target(request, object_id)
        return user is not None and user.pk != request.user.pk

    # Detail actions (top of the user page). Each confirms in a dialog, then POSTs.

    @action(
        description="Confirm email",
        icon="verified",
        permissions=["confirm_email"],
        url_path="confirm-email",
        dialog=_confirm_dialog(
            "Confirm email", "Mark this email as confirmed without a code from the user."
        ),
    )
    def confirm_email(self, request, form, object_id):
        user = self._target(request, object_id)
        _confirm(user)
        return self._done(request, user, "Confirmed email")

    @action(
        description="Resend confirmation code",
        icon="forward_to_inbox",
        permissions=["resend_confirmation"],
        url_path="resend-confirmation",
        dialog=_confirm_dialog(
            "Resend confirmation code",
            "Email a new 6-digit confirmation code. Earlier codes stop working. The user-facing "
            "send cooldown does not apply to admin sends.",
        ),
    )
    def resend_confirmation(self, request, form, object_id):
        user = self._target(request, object_id)
        # Admin intent: skip codes.can_send's cooldown and hourly cap on purpose.
        code = codes.issue_code(user, EmailCode.Purpose.CONFIRM_EMAIL)
        if not emails.send_confirm_email(user, code):
            return self._send_failed(request, user)
        return self._done(request, user, "Sent a new confirmation code")

    @action(
        description="Send password reset code",
        icon="lock_reset",
        permissions=["send_password_reset"],
        url_path="send-password-reset",
        dialog=_confirm_dialog(
            "Send password reset code",
            "Email a 6-digit password reset code. Earlier reset codes stop working. The "
            "user-facing send cooldown does not apply to admin sends.",
        ),
    )
    def send_password_reset(self, request, form, object_id):
        user = self._target(request, object_id)
        # Admin intent: skip codes.can_send's cooldown and hourly cap on purpose.
        code = codes.issue_code(user, EmailCode.Purpose.RESET_PASSWORD)
        if not emails.send_reset_password(user, code):
            return self._send_failed(request, user)
        return self._done(request, user, "Sent a password reset code")

    @action(
        description="End all sessions",
        icon="logout",
        variant=ActionVariant.WARNING,
        permissions=["end_sessions"],
        url_path="end-sessions",
        dialog=_confirm_dialog(
            "End all sessions",
            "Sign this user out on every device. They can sign in again with their password.",
        ),
    )
    def end_sessions(self, request, form, object_id):
        user = self._target(request, object_id)
        sessions.revoke_all(user, ADMIN_REASON)
        return self._done(request, user, "Ended all sessions")

    @action(
        description="Deactivate",
        icon="block",
        variant=ActionVariant.DANGER,
        permissions=["deactivate"],
        url_path="deactivate",
        dialog=_confirm_dialog(
            "Deactivate", "Block sign-in and end every session now. You can reactivate later."
        ),
    )
    def deactivate(self, request, form, object_id):
        user = self._target(request, object_id)
        lifecycle.deactivate(user)
        return self._done(request, user, "Deactivated")

    @action(
        description="Reactivate",
        icon="check_circle",
        variant=ActionVariant.SUCCESS,
        permissions=["reactivate"],
        url_path="reactivate",
        dialog=_confirm_dialog("Reactivate", "Allow this user to sign in again."),
    )
    def reactivate(self, request, form, object_id):
        user = self._target(request, object_id)
        lifecycle.reactivate(user)
        return self._done(request, user, "Reactivated")

    @action(
        description="Restore from deletion",
        icon="restore",
        variant=ActionVariant.SUCCESS,
        permissions=["restore"],
        url_path="restore",
        dialog=_confirm_dialog(
            "Restore from deletion", "Cancel the scheduled deletion and keep this account."
        ),
    )
    def restore(self, request, form, object_id):
        user = self._target(request, object_id)
        lifecycle.restore(user)
        return self._done(request, user, "Restored from deletion")

    @action(
        description="Schedule deletion",
        icon="schedule",
        variant=ActionVariant.DANGER,
        permissions=["schedule_deletion"],
        url_path="schedule-deletion",
        dialog=_confirm_dialog(
            "Schedule deletion",
            "As if they deleted it in the app (e.g. asked by email from this address): end every"
            " session, email them, and delete the account after 30 days unless they sign in and"
            " restore it.",
        ),
    )
    def schedule_deletion(self, request, form, object_id):
        user = self._target(request, object_id)
        lifecycle.schedule_deletion(user)
        return self._done(request, user, "Scheduled for deletion")

    @action(
        description="Delete now",
        icon="delete_forever",
        variant=ActionVariant.DANGER,
        permissions=["delete_now"],
        url_path="delete-now",
    )
    def delete_now(self, request, object_id):
        user = get_object_or_404(User, pk=object_id)
        if request.method == "POST" and request.POST.get("confirm") == "yes":
            email = user.email
            self.log_deletions(request, [user])
            lifecycle.purge(user)
            self.message_user(
                request, f"Deleted {email} and retired {user.public_id}.", messages.SUCCESS
            )
            return HttpResponseRedirect(reverse("admin:accounts_user_changelist"))
        context = {
            **self.admin_site.each_context(request),
            "title": f"Delete {user.email} now?",
            "opts": self.opts,
            "object": user,
            "live_sessions": user.sessions.filter(live_session_q()).count(),
            "change_url": reverse("admin:accounts_user_change", args=[user.pk]),
        }
        return TemplateResponse(request, "admin/accounts/user/delete_now.html", context)

    # Bulk actions (change list "Action" menu)

    @action(description="Confirm email of selected users", permissions=["change"])
    def confirm_email_selected(self, request, queryset):
        self._bulk(
            request, queryset.filter(email_confirmed_at__isnull=True), _confirm, "Confirmed email"
        )

    @action(description="End all sessions of selected users", permissions=["change"])
    def end_sessions_selected(self, request, queryset):
        self._bulk(
            request,
            queryset,
            lambda u: sessions.revoke_all(u, ADMIN_REASON),
            "Ended all sessions",
        )

    @action(description="Deactivate selected users", permissions=["change"])
    def deactivate_selected(self, request, queryset):
        self._bulk(
            request, queryset.filter(is_active=True), lifecycle.deactivate, "Deactivated", True
        )

    @action(description="Reactivate selected users", permissions=["change"])
    def reactivate_selected(self, request, queryset):
        self._bulk(request, queryset.filter(is_active=False), lifecycle.reactivate, "Reactivated")

    @action(description="Restore selected users from deletion", permissions=["change"])
    def restore_selected(self, request, queryset):
        self._bulk(
            request,
            queryset.filter(deletion_requested_at__isnull=False),
            lifecycle.restore,
            "Restored from deletion",
        )


def _confirm(user):
    if user.email_confirmed_at is None:
        user.email_confirmed_at = timezone.now()
        user.save(update_fields=["email_confirmed_at"])


# Sessions


@admin.register(Session)
class SessionAdmin(BaseAdmin):
    list_display = (
        "user",
        "device_label",
        "live_badge",
        "created_at",
        "last_refreshed_at",
        "generation",
        "revoked_at",
        "revoke_reason",
    )
    list_filter = (
        LiveSessionFilter,
        "revoke_reason",
        ("last_refreshed_at", RangeDateTimeFilter),
    )
    search_fields = ("user__email", "user__public_id", "device_label")
    list_select_related = ("user",)
    readonly_fields = (
        "user",
        "device_label",
        "created_at",
        "last_refreshed_at",
        "generation",
        "rotated_at",
        "revoked_at",
        "revoke_reason",
        "live_badge",
    )
    fields = readonly_fields
    actions = ("end_selected_sessions",)
    actions_row = ("end_session",)
    actions_detail = ("end_session",)

    def has_add_permission(self, request):
        return False

    def has_end_session_permission(self, request, object_id=None):
        return self.has_change_permission(request)

    @display(description="Status", label={"Live": "success", "Ended": "danger"})
    def live_badge(self, obj):
        return "Live" if obj.is_live else "Ended"

    @action(description="End selected sessions", permissions=["change"])
    def end_selected_sessions(self, request, queryset):
        ended = 0
        for session in queryset.filter(revoked_at__isnull=True):
            sessions.revoke(session, ADMIN_REASON)
            log_admin_action(request, session, "Ended session")
            ended += 1
        self.message_user(request, f"Ended {ended} session(s).", messages.SUCCESS)

    @action(
        description="End session",
        icon="logout",
        variant=ActionVariant.WARNING,
        permissions=["end_session"],
        url_path="end",
        dialog=_confirm_dialog("End session", "Sign this device out."),
    )
    def end_session(self, request, form, object_id):
        session = get_object_or_404(Session, pk=object_id)
        if session.revoked_at is None:
            sessions.revoke(session, ADMIN_REASON)
            log_admin_action(request, session, "Ended session")
            self.message_user(request, f"Ended session: {session}", messages.SUCCESS)
        else:
            self.message_user(request, "This session had already ended.", messages.INFO)
        return redirect_after_action(
            request, reverse("admin:accounts_session_change", args=[session.pk])
        )


# Email codes and retired IDs: read-only records.


class ReadOnlyAdmin(BaseAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmailCode)
class EmailCodeAdmin(ReadOnlyAdmin):
    list_display = ("user", "purpose", "created_at", "expires_at", "attempts", "state_badge")
    list_filter = ("purpose", ("created_at", RangeDateTimeFilter))
    search_fields = ("user__email", "user__public_id")
    list_select_related = ("user",)
    exclude = ("code_hash",)

    @display(
        description="State",
        label={"Unused": "info", "Used": "success", "Expired": "warning", "Locked": "danger"},
    )
    def state_badge(self, obj):
        if obj.used_at is not None:
            return "Used"
        if obj.attempts >= codes.MAX_ATTEMPTS:
            return "Locked"
        if obj.expires_at <= timezone.now():
            return "Expired"
        return "Unused"


@admin.register(RetiredPublicId)
class RetiredPublicIdAdmin(ReadOnlyAdmin):
    list_display = ("public_id", "retired_at")
    search_fields = ("public_id",)
    list_filter = (("retired_at", RangeDateTimeFilter),)


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, BaseAdmin):
    pass
