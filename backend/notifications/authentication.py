from rest_framework_simplejwt.authentication import JWTAuthentication

from .middleware import set_current_user


class JWTAuthenticationWithUser(JWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            user, token = result
            set_current_user(user)
        return result
