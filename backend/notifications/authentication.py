from rest_framework_simplejwt.authentication import JWTAuthentication

from .middleware import set_current_user


class JWTAuthenticationWithUser(JWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            user, token = result
            set_current_user(user)
            # "Último acceso": actividad real, con tope (una escritura cada ~15 min).
            from accounts.services import touch_last_login

            touch_last_login(user)
        return result
