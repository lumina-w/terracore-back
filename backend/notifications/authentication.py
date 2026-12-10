from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

from notifications.middleware import set_current_user


class JWTAuthenticationWithUser(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        # Un access de antes de un cambio de contraseña ya no sirve aunque le
        # queden horas. Se compara con el usuario que simplejwt acaba de cargar:
        # no cuesta otra consulta.
        from accounts.services import SESSION_CLOSED_MSG, session_is_current

        if not session_is_current(user, validated_token):
            raise InvalidToken(SESSION_CLOSED_MSG)
        return user

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            user, token = result
            set_current_user(user)
            # "Último acceso": actividad real, con tope (una escritura cada ~15 min).
            from accounts.services import touch_last_login

            touch_last_login(user)
        return result
