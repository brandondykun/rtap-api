from django.urls import path

from .views import auth

urlpatterns = [
    path("auth/register/", auth.RegisterView.as_view(), name="auth-register"),
    path("auth/login/", auth.LoginView.as_view(), name="auth-login"),
    path("auth/refresh/", auth.RefreshView.as_view(), name="auth-refresh"),
    path("auth/logout/", auth.LogoutView.as_view(), name="auth-logout"),
    path("auth/confirm-email/", auth.ConfirmEmailView.as_view(), name="auth-confirm-email"),
    path(
        "auth/confirm-email/resend/",
        auth.ResendConfirmEmailView.as_view(),
        name="auth-confirm-email-resend",
    ),
    path("auth/jwks.json", auth.JwksView.as_view(), name="auth-jwks"),
]
