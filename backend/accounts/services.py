import logging
import re
import smtplib
import unicodedata

from django.conf import settings
from django.core.mail import send_mail
from rest_framework_simplejwt.tokens import RefreshToken


def _ascii_safe(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


logger = logging.getLogger(__name__)

# Única regla de contraseña del backend. La aplican el registro, el cambio de
# contraseña desde el perfil y el restablecimiento por enlace (que es también
# como un usuario invitado crea la suya). El frontend repite la misma regla en
# `src/lib/password.ts`; si cambias una, cambia la otra.
PASSWORD_MIN_LENGTH = 10
_PASSWORD_RULES = (
    (lambda pw: len(pw) >= PASSWORD_MIN_LENGTH, f"Mínimo {PASSWORD_MIN_LENGTH} caracteres."),
    (lambda pw: re.search(r"[A-Z]", pw) is not None, "Al menos una mayúscula."),
    (lambda pw: re.search(r"[a-z]", pw) is not None, "Al menos una minúscula."),
    (lambda pw: re.search(r"[^A-Za-z0-9]", pw) is not None, "Al menos un carácter especial."),
)


def password_policy_errors(password: str) -> list[str]:
    """Los requisitos de la regla que `password` no cumple, en orden."""
    password = password or ""
    return [message for check, message in _PASSWORD_RULES if not check(password)]


def update_tenant_company(
    user, *, farm_name="", nit=None, company_direction=None, nombre_legal=None
) -> None:
    """Datos de la empresa que un admin edita desde su propio perfil.

    `farm_name` renombra el tenant; `nit`, `company_direction` y `nombre_legal`
    van a la primera `Company` del tenant, que se crea si no existe. Un valor
    `None` deja el campo como está; un string vacío en `nombre_legal` también,
    porque la razón social no puede quedar en blanco.
    """
    from core.models import Company

    tenant = user.tenant
    if farm_name:
        tenant.name = farm_name
        tenant.save(update_fields=["name"])

    if nombre_legal is not None:
        nombre_legal = nombre_legal.strip() or None
    if nit is None and company_direction is None and nombre_legal is None:
        return

    company = tenant.companies.order_by("created_at").first()
    if company is None:
        company = Company.objects.create(tenant=tenant, owner=user, nombre_legal=tenant.name)
    update_fields = []
    if nit is not None:
        company.nit = nit.strip()
        update_fields.append("nit")
    if company_direction is not None:
        company.direction = company_direction.strip()
        update_fields.append("direction")
    if nombre_legal is not None:
        company.nombre_legal = nombre_legal
        update_fields.append("nombre_legal")
    company.save(update_fields=update_fields)


def blacklist_refresh_token(token_str: str) -> None:
    try:
        RefreshToken(token_str).blacklist()
    except Exception:
        logger.exception("Error blacklisting refresh token")
        raise


def send_confirmation_email(email: str, code: str) -> None:
    try:
        send_mail(
            subject="Confirma tu cuenta TerraCore",
            message=f"Tu código de confirmación: {code}",
            from_email=None,
            recipient_list=[email],
            fail_silently=False,
        )
    except smtplib.SMTPException:
        # Sin el email: el log no es lugar para datos personales del usuario.
        logger.exception("SMTP error sending confirmation email")
        raise
    except Exception:
        logger.exception("Unexpected error sending confirmation email")
        raise


def send_password_reset_email(user, token: str) -> None:
    full_name = user.full_name or user.email
    url = f"{settings.FRONTEND_URL}/reset-password?token={token}"
    name = _ascii_safe(full_name)
    text_body = (
        f"Hola {name},\n\n"
        f"Restablece tu contrasena:\n{url}\n\n"
        "El link expira en 1 hora.\n\n"
        "Si no solicitaste este cambio, ignora este email."
    )
    html_body = (
        f"<p>Hola {name},</p>"
        f'<p><a href="{url}" style="background:#16a34a;color:#fff;padding:10px 20px;'
        f'border-radius:6px;text-decoration:none;font-weight:bold;">Restablecer contrasena</a></p>'
        f"<p>O copia este enlace:</p>"
        f"<pre>{url}</pre>"
        f"<p>El link expira en 1 hora.</p>"
        f"<p>Si no solicitaste este cambio, ignora este email.</p>"
    )
    try:
        send_mail(
            subject="Restablecer contrasena - TerraCore",
            message=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL or None,
            recipient_list=[user.email],
            html_message=html_body,
            fail_silently=False,
        )
    except smtplib.SMTPException:
        logger.exception("SMTP error sending password reset email to user %s", user.pk)
        raise
    except Exception:
        logger.exception("Unexpected error sending password reset email to user %s", user.pk)
        raise


def generate_tokens_for_user(user) -> dict:
    try:
        refresh = RefreshToken.for_user(user)
        refresh["tenant_id"] = str(user.tenant_id)
        refresh["role"] = user.role
        return {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        }
    except Exception:
        logger.exception("Error generating tokens for user %s", user.pk)
        raise
