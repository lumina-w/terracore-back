from django.urls import path
from .views import ConfirmEmailView, ForgotPasswordView, GoogleOAuthView, LoginView, LogoutView, RefreshView, RegisterView, ResetPasswordView

urlpatterns = [
    path("login/", LoginView.as_view(), name="auth-login"),
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("refresh/", RefreshView.as_view(), name="auth-refresh"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("confirm-email/", ConfirmEmailView.as_view(), name="confirm-email"),
    path("google/", GoogleOAuthView.as_view(), name="auth-google"),
    path("forgot-password/", ForgotPasswordView.as_view(), name="forgot-password"),
    path("reset-password/", ResetPasswordView.as_view(), name="reset-password"),
]
