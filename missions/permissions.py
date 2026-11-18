from rest_framework.permissions import BasePermission

from core.exceptions import ApiError
from core.site_settings import get_site_settings


class CanShare(BasePermission):
    """Sharing (invite create/accept) is available. Today that is the site-wide switch; the
    subscription check goes here."""

    def has_permission(self, request, view):
        if not get_site_settings().sharing_enabled:
            raise ApiError("sharing_disabled", "Sharing is currently unavailable.", 403)
        return True
