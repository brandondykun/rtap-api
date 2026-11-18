from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.identity import normalize_public_id
from accounts.models import User
from accounts.serializers import PublicUserSerializer
from accounts.views.auth import ThrottledView
from core.exceptions import ApiError
from core.permissions import IsEmailConfirmed
from core.schema import error_responses


class UserLookupView(ThrottledView):
    permission_classes = [IsAuthenticated, IsEmailConfirmed]
    throttle_scope = "user_lookup"

    @extend_schema(
        tags=["Users"],
        summary="Look up a user",
        description=(
            "Find a user by their public ID, to check who it is before inviting them. Returns"
            " only public details (public ID and callsign), never the email. Unknown, deactivated"
            " and deleting accounts are all 404. Needs a confirmed email; rate limited."
        ),
        responses={200: PublicUserSerializer, **error_responses(401, 403, 404, 429)},
    )
    def get(self, request, public_id):
        pid = normalize_public_id(public_id)
        user = (
            User.objects.filter(public_id=pid, is_active=True, deletion_due_at__isnull=True).first()
            if pid
            else None
        )
        if user is None:
            raise ApiError("not_found", "No user with that ID.", 404)
        return Response(PublicUserSerializer(user).data)
