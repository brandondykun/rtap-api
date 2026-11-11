"""Transactional emails, rendered from accounts/email/*.{txt,html}.

Every send happens after the change it reports is saved, so a failing mail server is logged and
reported as False, never raised: the request still succeeds (and forgot-password still can't
reveal whether an account exists). The user can ask for a new code.
"""

import logging

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from .codes import CODE_TTL

logger = logging.getLogger("accounts")


def _send(user, subject: str, template: str, context: dict) -> bool:
    context = {"user": user, **context}
    message = EmailMultiAlternatives(
        subject,
        render_to_string(f"accounts/email/{template}.txt", context),
        to=[user.email],
    )
    message.attach_alternative(
        render_to_string(f"accounts/email/{template}.html", context), "text/html"
    )
    try:
        message.send()
    except Exception:
        logger.exception("Failed to send the %s email to user %s.", template, user.pk)
        return False
    return True


def _minutes() -> int:
    return int(CODE_TTL.total_seconds() // 60)


def send_confirm_email(user, code: str) -> bool:
    return _send(
        user, "Confirm your rtap email", "confirm_email", {"code": code, "minutes": _minutes()}
    )


def send_reset_password(user, code: str) -> bool:
    return _send(
        user, "Reset your rtap password", "reset_password", {"code": code, "minutes": _minutes()}
    )


def send_deletion_scheduled(user) -> bool:
    return _send(
        user,
        "Your rtap account is scheduled for deletion",
        "deletion_scheduled",
        {"due_at": user.deletion_due_at},
    )
