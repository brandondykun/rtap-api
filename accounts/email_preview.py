"""Development-only preview of the transactional emails, at /dev/emails/ (404 unless DJANGO_DEBUG).

Each email renders with sample values through the same templates and render() the senders use, so
what shows here is what goes out: the HTML at desktop and phone widths, and the plain-text version.
"""

from datetime import timedelta

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render as render_page
from django.utils import timezone

from . import emails
from .codes import CODE_TTL
from .models import User


def samples() -> dict[str, dict]:
    """Sample values for each email (also used by manage.py send_test_email)."""
    minutes = int(CODE_TTL.total_seconds() // 60)
    return {
        "confirm_email": {"code": "482913", "minutes": minutes},
        "reset_password": {"code": "735204", "minutes": minutes},
        "deletion_scheduled": {
            "due_at": timezone.now() + timedelta(days=settings.ACCOUNT_DELETION_DAYS)
        },
    }


def _require_debug() -> None:
    if not settings.DEBUG:
        raise Http404


def index(request):
    _require_debug()
    items = [(name, emails.SUBJECTS[name]) for name in samples()]
    return render_page(request, "accounts/dev/email_index.html", {"items": items})


def detail(request, name: str):
    _require_debug()
    values = samples()
    if name not in values:
        raise Http404
    user = User(email="sample@example.com")
    text, html = emails.render(name, {"user": user, **values[name]})
    part = request.GET.get("part")
    if part == "html":
        return HttpResponse(html)
    if part == "text":
        return HttpResponse(text, content_type="text/plain; charset=utf-8")
    return render_page(
        request,
        "accounts/dev/email_detail.html",
        {
            "name": name,
            "subject": emails.SUBJECTS[name],
            "sender": settings.DEFAULT_FROM_EMAIL,
            "to": user.email,
            "html": html,
            "text": text,
            "items": [(n, emails.SUBJECTS[n]) for n in values],
        },
    )
