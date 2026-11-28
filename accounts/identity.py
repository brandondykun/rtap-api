import re
import secrets

from django.core.exceptions import ValidationError

PUBLIC_ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
PUBLIC_ID_LENGTH = 8

_PUBLIC_ID_RE = re.compile(rf"[{PUBLIC_ID_ALPHABET}]{{{PUBLIC_ID_LENGTH}}}")
_CALLSIGN_RE = re.compile(r"[A-Z0-9][A-Z0-9 -]{0,15}")


def generate_public_id() -> str:
    """Return a random id formatted as XXXX-XXXX."""
    chars = "".join(secrets.choice(PUBLIC_ID_ALPHABET) for _ in range(PUBLIC_ID_LENGTH))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_public_id(raw: str) -> str | None:
    """Canonical XXXX-XXXX form of user input, or None if it can't be a valid id."""
    value = raw.strip().upper()
    compact = value[:4] + value[5:] if value[4:5] == "-" else value
    if not _PUBLIC_ID_RE.fullmatch(compact):
        return None
    return f"{compact[:4]}-{compact[4:]}"


def normalize_callsign(raw: str) -> str:
    """Trim and uppercase a callsign; blank is allowed. Raises ValidationError if invalid."""
    value = re.sub(r" {2,}", " ", raw.strip().upper())
    if value and not _CALLSIGN_RE.fullmatch(value):
        raise ValidationError(
            "Callsign must be 1-16 characters: letters, digits, spaces or hyphens, "
            "starting with a letter or digit.",
            code="invalid_callsign",
        )
    return value
