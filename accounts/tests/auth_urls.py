"""A throwaway protected route for authentication tests."""

from django.urls import path
from rest_framework.response import Response
from rest_framework.views import APIView


class WhoAmI(APIView):
    def get(self, request):
        return Response({"id": str(request.user.id), "sid": str(request.session_obj.id)})


urlpatterns = [path("whoami/", WhoAmI.as_view(), name="whoami")]
