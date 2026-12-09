"""Transactional emails, rendered from accounts/email/*.{txt,html}.

Each email has an HTML version (base.html, the app's dark theme) and a plain-text one with the same
words, sent together as multipart/alternative. Preview them in development at /dev/emails/
(accounts/email_preview.py); a new email goes in SUBJECTS and in that file's samples.

Every send happens after the change it reports is saved, so a failing mail server is logged and
reported as False, never raised: the request still succeeds (and forgot-password still can't
reveal whether an account exists). The user can ask for a new code.
"""

import logging

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from .codes import CODE_TTL

logger = logging.getLogger("accounts")


SUBJECTS = {
    "confirm_email": "Confirm your RTAP email",
    "reset_password": "Reset your RTAP password",
    "deletion_scheduled": "Your RTAP account is scheduled for deletion",
}


def render(template: str, context: dict) -> tuple[str, str]:
    """The plain-text and HTML bodies of one email."""
    text = render_to_string(f"accounts/email/{template}.txt", context).strip() + "\n"
    html = render_to_string(f"accounts/email/{template}.html", context)
    return text, html


def build(template: str, to: str, context: dict) -> EmailMultiAlternatives:
    """One email, plain text with the HTML as its alternative (multipart/alternative)."""
    text, html = render(template, context)
    message = EmailMultiAlternatives(SUBJECTS[template], text, to=[to])
    message.attach_alternative(html, "text/html")
    return message


def _send(user, template: str, context: dict) -> bool:
    message = build(template, user.email, {"user": user, **context})
    try:
        message.send()
    except Exception:
        logger.exception("Failed to send the %s email to user %s.", template, user.pk)
        return False
    return True


def _minutes() -> int:
    return int(CODE_TTL.total_seconds() // 60)


def send_confirm_email(user, code: str) -> bool:
    return _send(user, "confirm_email", {"code": code, "minutes": _minutes()})


def send_reset_password(user, code: str) -> bool:
    return _send(user, "reset_password", {"code": code, "minutes": _minutes()})


def send_deletion_scheduled(user) -> bool:
    return _send(user, "deletion_scheduled", {"due_at": user.deletion_due_at})
