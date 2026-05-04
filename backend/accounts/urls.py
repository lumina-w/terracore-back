
from django.urls import path

<<<<<<< HEAD
from .views import LoginView, LogoutView, RefreshView, RegisterView


=======
from .views import ConfirmEmailView, LoginView, LogoutView, RefreshView, RegisterView
>>>>>>> fix/auth-integration

urlpatterns = [

    path("login/", LoginView.as_view(), name="auth-login"),

    path("register/", RegisterView.as_view(), name="auth-register"),

    path("refresh/", RefreshView.as_view(), name="auth-refresh"),

    path("logout/", LogoutView.as_view(), name="auth-logout"),
<<<<<<< HEAD

=======
    path("register/", RegisterView.as_view(), name="auth-register"),
    path("confirm-email/", ConfirmEmailView.as_view(), name="confirm-email"),
>>>>>>> fix/auth-integration
]

