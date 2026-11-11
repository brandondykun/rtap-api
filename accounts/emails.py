"""Transactional emails, rendered from accounts/email/*.{txt,html}."""

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from .codes import CODE_TTL


def _send(user, subject: str, template: str, context: dict) -> None:
    context = {"user": user, **context}
    message = EmailMultiAlternatives(
        subject,
        render_to_string(f"accounts/email/{template}.txt", context),
        to=[user.email],
    )
    message.attach_alternative(
        render_to_string(f"accounts/email/{template}.html", context), "text/html"
    )
    message.send()


def _minutes() -> int:
    return int(CODE_TTL.total_seconds() // 60)


def send_confirm_email(user, code: str) -> None:
    _send(user, "Confirm your rtap email", "confirm_email", {"code": code, "minutes": _minutes()})


def send_reset_password(user, code: str) -> None:
    _send(user, "Reset your rtap password", "reset_password", {"code": code, "minutes": _minutes()})


def send_deletion_scheduled(user) -> None:
    _send(
        user,
        "Your rtap account is scheduled for deletion",
        "deletion_scheduled",
        {"due_at": user.deletion_due_at},
    )
