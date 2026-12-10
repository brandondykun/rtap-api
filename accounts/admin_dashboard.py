"""Numbers and lists for the admin dashboard (templates/admin/index.html)."""

from datetime import timedelta

from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html

from missions.admin_activity import activity_dashboard
from missions.admin_dashboard import mission_dashboard

from .models import User

RECENT_SIGNUPS = 10
PENDING_LIST = 25


def dashboard_callback(request, context):
    now = timezone.now()
    stats = User.objects.aggregate(
        total=Count("pk"),
        confirmed=Count("pk", filter=Q(email_confirmed_at__isnull=False)),
        unconfirmed=Count("pk", filter=Q(email_confirmed_at__isnull=True)),
        pending_deletion=Count("pk", filter=Q(deletion_requested_at__isnull=False)),
        inactive=Count("pk", filter=Q(is_active=False)),
        signups_7d=Count("pk", filter=Q(date_joined__gte=now - timedelta(days=7))),
        signups_30d=Count("pk", filter=Q(date_joined__gte=now - timedelta(days=30))),
    )
    users_url = reverse("admin:accounts_user_changelist")
    links = {
        "total": users_url,
        "confirmed": f"{users_url}?email_confirmed=yes",
        "unconfirmed": f"{users_url}?email_confirmed=no",
        "pending_deletion": f"{users_url}?pending_deletion=yes",
        "inactive": f"{users_url}?is_active__exact=0",
        "signups_7d": f"{users_url}?date_joined_from={_days_ago(now, 7)}",
        "signups_30d": f"{users_url}?date_joined_from={_days_ago(now, 30)}",
    }
    recent = list(User.objects.order_by("-date_joined")[:RECENT_SIGNUPS])
    pending = list(
        User.objects.filter(deletion_requested_at__isnull=False).order_by("deletion_due_at")[
            :PENDING_LIST
        ]
    )
    context.update(
        {
            "stats": stats,
            "users_url": users_url,
            "cards": _cards(stats, links),
            **mission_dashboard(),
            **activity_dashboard(now),
            "recent_signups": recent,
            "pending_deletions": pending,
            "recent_table": {
                "headers": ["Email", "Public ID", "Confirmed", "Joined"],
                "rows": [
                    [
                        _user_link(u),
                        u.public_id,
                        "Yes" if u.email_confirmed else "No",
                        _when(u.date_joined),
                    ]
                    for u in recent
                ],
            },
            "pending_table": {
                "headers": ["Email", "Public ID", "Requested", "Deleted on"],
                "rows": [
                    [
                        _user_link(u),
                        u.public_id,
                        _when(u.deletion_requested_at),
                        _when(u.deletion_due_at),
                    ]
                    for u in pending
                ],
            },
        }
    )
    return context


def _user_link(user):
    url = reverse("admin:accounts_user_change", args=[user.pk])
    return format_html(
        '<a href="{}" class="text-primary-600 dark:text-primary-500">{}</a>', url, user.email
    )


def _when(value):
    return date_format(timezone.localtime(value), "DATETIME_FORMAT") if value else "-"


def _days_ago(now, days: int) -> str:
    return timezone.localdate(now - timedelta(days=days)).isoformat()


CARDS = (
    ("total", "Users", "group"),
    ("confirmed", "Confirmed", "verified"),
    ("unconfirmed", "Unconfirmed", "mark_email_unread"),
    ("pending_deletion", "Scheduled for deletion", "auto_delete"),
    ("inactive", "Deactivated", "block"),
    ("signups_7d", "Sign-ups, last 7 days", "person_add"),
    ("signups_30d", "Sign-ups, last 30 days", "calendar_month"),
)


def _cards(stats, links):
    return [
        {"title": title, "icon": icon, "value": stats[key], "href": links[key]}
        for key, title, icon in CARDS
    ]
