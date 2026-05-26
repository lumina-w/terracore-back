from django.urls import path
from .views import (
    AcceptInvitationView, ChangePasswordView, CompanyListCreateView, ConfirmEmailView,
    ForgotPasswordView, GoogleOAuthView, InviteUserView, LoginView, LogoutView, MeView,
    RefreshView, RegisterView, ResendConfirmationView, ResetPasswordView,
    UserDetailView, UserListCreateView, UserResetPasswordView,
)

urlpatterns = [
    path("login/", LoginView.as_view(), name="auth-login"),
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("refresh/", RefreshView.as_view(), name="auth-refresh"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("confirm-email/", ConfirmEmailView.as_view(), name="confirm-email"),
    path("resend-confirmation/", ResendConfirmationView.as_view(), name="resend-confirmation"),
    path("google/", GoogleOAuthView.as_view(), name="auth-google"),
    path("forgot-password/", ForgotPasswordView.as_view(), name="forgot-password"),
    path("reset-password/", ResetPasswordView.as_view(), name="reset-password"),
    path('users/', UserListCreateView.as_view(), name='user-list-create'),
    path('users/me/', MeView.as_view(), name='user-me'),
    path('users/me/change-password/', ChangePasswordView.as_view(), name='user-change-password'),
    path('users/<uuid:pk>/', UserDetailView.as_view(), name='user-detail'),
    path('users/<uuid:pk>/reset-password/', UserResetPasswordView.as_view(), name='user-reset-password'),
    path('companies/', CompanyListCreateView.as_view(), name='company-list-create'),
    path('invite/', InviteUserView.as_view(), name='invite-user'),
    path('accept-invitation/', AcceptInvitationView.as_view(), name='accept-invitation'),
]
