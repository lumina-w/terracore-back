from django.core.mail import send_mail
from rest_framework_simplejwt.tokens import RefreshToken


def blacklist_refresh_token(token_str: str) -> None:
    RefreshToken(token_str).blacklist()


def send_confirmation_email(email: str, code: str) -> None:
    send_mail(
        subject="Confirma tu cuenta TerraCore",
        message=f"Tu código de confirmación: {code}",
        from_email=None,
        recipient_list=[email],
        fail_silently=False,
    )


def generate_tokens_for_user(user) -> dict:
    refresh = RefreshToken.for_user(user)
    refresh["tenant_id"] = str(user.tenant_id)
    refresh["role"] = user.role
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
    }
