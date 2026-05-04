from django.urls import path
from .views import LoginView, LogoutView, RefreshView, RegisterView, ConfirmEmailView, GoogleOAuthView

urlpatterns = [
    path("login/", LoginView.as_view(), name="auth-login"),
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("refresh/", RefreshView.as_view(), name="auth-refresh"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("confirm-email/", ConfirmEmailView.as_view(), name="confirm-email"),
    path("google/", GoogleOAuthView.as_view(), name="auth-google"),
]
