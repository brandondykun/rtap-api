from rest_framework.permissions import BasePermission

from core.exceptions import ApiError
from core.site_settings import get_site_settings
from subscriptions.access import require_subscription


class CanShare(BasePermission):
    """Sharing (invite create/accept) is available: the site-wide switch is on (403
    sharing_disabled) and the user has an active subscription (403 subscription_required)."""

    def has_permission(self, request, view):
        if not get_site_settings().sharing_enabled:
            raise ApiError("sharing_disabled", "Sharing is currently unavailable.", 403)
        require_subscription(request.user)
        return True


def require_callsign(user) -> None:
    """Sharing shows people by callsign, so a user without one can't invite, accept, request or
    approve."""
    if not user.preferred_callsign:
        raise ApiError("callsign_required", "Set a callsign so your team can see who you are", 403)
