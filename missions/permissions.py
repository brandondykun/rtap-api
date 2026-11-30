from rest_framework.permissions import BasePermission

from core.exceptions import ApiError
from core.site_settings import get_site_settings


class CanShare(BasePermission):
    """Sharing (invites and join requests) is switched on site-wide (403 sharing_disabled).
    No subscription is needed: only the host pays, which starting the mission checks."""

    def has_permission(self, request, view):
        if not get_site_settings().sharing_enabled:
            raise ApiError("sharing_disabled", "Sharing is currently unavailable.", 403)
        return True


def require_callsign(user) -> None:
    """Sharing shows people by callsign, so a user without one can't invite, accept, request or
    approve."""
    if not user.preferred_callsign:
        raise ApiError("callsign_required", "Set a callsign so your team can see who you are", 403)
