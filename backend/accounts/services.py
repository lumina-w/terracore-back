from django.conf import settings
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


def send_password_reset_email(user, token: str) -> None:
    full_name = user.full_name or user.email
    send_mail(
        subject="Restablecer tu contraseña — TerraCore",
        message=(
            f"Hola {full_name}, hacé clic en el siguiente link para restablecer tu contraseña: "
            f"{settings.FRONTEND_URL}/reset-password?token={token}\n\n"
            "El link expira en 1 hora.\n\n"
            "Si no solicitaste este cambio, ignorá este email."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def send_invitation_email(user, token: str, tenant_name: str) -> None:
    full_name = user.full_name or user.email
    send_mail(
        subject=f"Te invitaron a TerraCore — {tenant_name}",
        message=(
            f"Hola {full_name},\n\n"
            f"Fuiste invitado a unirte a {tenant_name} en TerraCore.\n\n"
            f"Establecé tu contraseña y activá tu cuenta en:\n"
            f"{settings.FRONTEND_URL}/accept-invitation?token={token}\n\n"
            "El link expira en 7 días.\n\n"
            "Si recibiste este email por error, podés ignorarlo."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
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



