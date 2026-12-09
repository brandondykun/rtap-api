from django.http import JsonResponse

from .views import HEALTH_PATH, database_ok


class HealthCheckMiddleware:
    """Answers GET /api/v1/health/ before anything reads the Host header.

    App Platform's HTTP health check calls the instance by its own address (or with no Host at
    all), never the app's domain, so Django's allowed-hosts check would refuse it with a 400 and
    fail every deploy. This answer reveals nothing but up or down; every other path keeps the
    host check. First in MIDDLEWARE.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == HEALTH_PATH and request.method in ("GET", "HEAD"):
            if database_ok():
                return JsonResponse({"status": "ok"})
            return JsonResponse({"status": "database unavailable"}, status=503)
        return self.get_response(request)
