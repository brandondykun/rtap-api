from drf_spectacular.utils import extend_schema
from rest_framework.generics import RetrieveUpdateAPIView

from accounts.serializers import UserSerializer
from core.schema import error_responses


class MeView(RetrieveUpdateAPIView):
    serializer_class = UserSerializer
    http_method_names = ["get", "patch"]

    def get_object(self):
        return self.request.user

    @extend_schema(
        tags=["Account"],
        summary="My profile",
        description=(
            "The signed-in user: email, whether it is confirmed, public ID (what others use to"
            " find and invite them) and preferred callsign."
        ),
        responses={200: UserSerializer, **error_responses(401)},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        tags=["Account"],
        summary="Update my profile",
        description="Change the preferred callsign. The other fields are read-only.",
        request=UserSerializer,
        responses={200: UserSerializer, **error_responses(400, 401)},
    )
    def patch(self, request, *args, **kwargs):
        return super().patch(request, *args, **kwargs)
