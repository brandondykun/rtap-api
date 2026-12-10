"""The admin's title for a subscription or Op Pass card (unfold's `get_inline_title`): the
access, a status icon and the date that matters, e.g. "Squad Subscription · Expires Nov 30,
2036". The card opens to show the rest."""

from datetime import datetime

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html

# (label, Material Symbols icon, colour classes from unfold's stylesheet)
ACTIVE = ("Active", "check_circle", "text-green-700 dark:text-green-400")
EXPIRED = ("Expired", "cancel", "text-red-600 dark:text-red-400")
WAITING = ("Not started", "schedule", "text-base-400 dark:text-base-500")


def _day(when: datetime) -> str:
    return date_format(timezone.localtime(when), "M j, Y")


def status_and_when(sub, now: datetime) -> tuple[tuple[str, str, str], str]:
    """Which icon, and the date line, for `sub` at `now`."""
    if sub.kind == sub.Kind.OP_PASS and sub.expires_at is None:
        return WAITING, "Not used yet"
    if sub.starts_at > now:
        return WAITING, f"Starts {_day(sub.starts_at)}"
    if sub.expires_at is None:
        return ACTIVE, "Never expires"
    if now < sub.expires_at:
        return ACTIVE, f"Expires {_day(sub.expires_at)}"
    return EXPIRED, f"Expired {_day(sub.expires_at)}"


def inline_title(sub, now: datetime | None = None) -> str:
    (label, icon, colour), when = status_and_when(sub, now or timezone.now())
    # The icon lets clicks through to the title, which is what opens and closes the card.
    return format_html(
        '<span class="material-symbols-outlined pointer-events-none mr-2 align-middle {}"'
        ' title="{}" aria-label="{}">{}</span>{} {} · {}',
        colour,
        label,
        label,
        icon,
        sub.get_plan_display(),
        sub.get_kind_display(),
        when,
    )
