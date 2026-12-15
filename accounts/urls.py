from django.urls import path

from .views import account, auth, lookup, me, password, terms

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
    path("auth/change-email/", auth.ChangeEmailView.as_view(), name="auth-change-email"),
    path(
        "auth/password/forgot/", password.ForgotPasswordView.as_view(), name="auth-password-forgot"
    ),
    path("auth/password/reset/", password.ResetPasswordView.as_view(), name="auth-password-reset"),
    path("me/", me.MeView.as_view(), name="me"),
    path("me/change-password/", password.ChangePasswordView.as_view(), name="me-change-password"),
    path("me/agree-terms/", terms.AgreeTermsView.as_view(), name="me-agree-terms"),
    path("me/delete/", account.DeleteAccountView.as_view(), name="me-delete"),
    path("auth/restore/", account.RestoreAccountView.as_view(), name="auth-restore"),
    path("users/lookup/<str:public_id>/", lookup.UserLookupView.as_view(), name="user-lookup"),
    path("auth/jwks.json", auth.JwksView.as_view(), name="auth-jwks"),
]
