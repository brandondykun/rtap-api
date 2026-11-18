"""Mission and sync numbers for the admin dashboard (templates/admin/index.html)."""

from django.db.models import Count, Min, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from .models import Mission, MissionInvite, MissionMember, RefusedUpload, SetAsideOperation


def mission_dashboard():
    """Cards linking to the filtered changelists, and the oldest waiting departure."""
    missions = Mission.objects.aggregate(active=Count("pk", filter=Q(deleted_at__isnull=True)))
    departures = MissionMember.objects.filter(state=MissionMember.State.DEPARTING).aggregate(
        waiting=Count("pk"), oldest=Min("departed_at")
    )

    def link(model, query=""):
        url = reverse(f"admin:missions_{model}_changelist")
        return f"{url}?{query}" if query else url

    oldest = departures["oldest"]
    cards = [
        ("Missions", "map", missions["active"], link("mission", "state=active")),
        (
            "Pending invites",
            "mail",
            MissionInvite.objects.count(),
            link("missioninvite"),
        ),
        (
            "Waiting departures",
            "logout",
            departures["waiting"],
            link("missionmember", "state=departing"),
        ),
        (
            "Oldest waiting departure",
            "schedule",
            date_format(timezone.localtime(oldest), "DATETIME_FORMAT") if oldest else "-",
            link("missionmember", "state=departing"),
        ),
        (
            "Unresolved refused uploads",
            "report",
            RefusedUpload.objects.filter(resolved_at__isnull=True).count(),
            link("refusedupload", "resolved=no"),
        ),
        (
            "Unresolved set-aside operations",
            "inventory_2",
            SetAsideOperation.objects.filter(resolved_at__isnull=True).count(),
            link("setasideoperation", "resolved=no"),
        ),
    ]
    return {
        "mission_cards": [
            {"title": title, "icon": icon, "value": value, "href": href}
            for title, icon, value, href in cards
        ],
        "oldest_departure": oldest,
    }
