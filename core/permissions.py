from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission


class IsEmailConfirmed(BasePermission):
    code = "email_not_confirmed"
    message = "Confirm your email address to use this feature."

    def has_permission(self, request, view):
        user = request.user
        if user and user.is_authenticated and user.email_confirmed:
            return True
        raise PermissionDenied(detail=self.message, code=self.code)
