from django.urls import path
from .views import (
    ChangePasswordView, CompanyListCreateView, ConfirmEmailView,
    ForgotPasswordView, GoogleOAuthView, LoginView, LogoutView, MeView,
    RefreshView, RegisterView, ResendConfirmationView, ResetPasswordView,
    UserDetailView, UserListCreateView, UserResetPasswordView,
)

urlpatterns = [
    path("iniciar-sesion/", LoginView.as_view(), name="auth-login"),
    path("registro/", RegisterView.as_view(), name="auth-register"),
    path("renovar-token/", RefreshView.as_view(), name="auth-refresh"),
    path("cerrar-sesion/", LogoutView.as_view(), name="auth-logout"),
    path("confirmar-correo/", ConfirmEmailView.as_view(), name="confirm-email"),
    path("reenviar-confirmacion/", ResendConfirmationView.as_view(), name="resend-confirmation"),
    path("google/", GoogleOAuthView.as_view(), name="auth-google"),
    path("olvide-contrasena/", ForgotPasswordView.as_view(), name="forgot-password"),
    path("restablecer-contrasena/", ResetPasswordView.as_view(), name="reset-password"),
    path('usuarios/', UserListCreateView.as_view(), name='user-list-create'),
    path('usuarios/perfil/', MeView.as_view(), name='user-me'),
    path('usuarios/perfil/cambiar-contrasena/', ChangePasswordView.as_view(), name='user-change-password'),
    path('usuarios/<uuid:pk>/', UserDetailView.as_view(), name='user-detail'),
    path('usuarios/<uuid:pk>/restablecer-contrasena/', UserResetPasswordView.as_view(), name='user-reset-password'),
    path('empresas/', CompanyListCreateView.as_view(), name='company-list-create'),
]
