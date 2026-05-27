import logging
import smtplib
import unicodedata
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from django.conf import settings
from django.core.mail import get_connection, send_mail
from rest_framework_simplejwt.tokens import RefreshToken


def _ascii_safe(text: str) -> str:
    return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')

logger = logging.getLogger(__name__)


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
        logger.exception("SMTP error sending confirmation email to %s", email)
        raise
    except Exception:
        logger.exception("Unexpected error sending confirmation email to %s", email)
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
        # us-ascii charset forces 7bit CTE — no quoted-printable, URLs appear literally
        msg = MIMEMultipart('alternative')
        msg['Subject'] = 'Restablecer contrasena - TerraCore'
        msg['From'] = settings.DEFAULT_FROM_EMAIL or ''
        msg['To'] = user.email
        msg.attach(MIMEText(text_body, 'plain', 'us-ascii'))
        msg.attach(MIMEText(html_body, 'html', 'us-ascii'))

        connection = get_connection()
        connection.open()
        try:
            connection.connection.sendmail(
                settings.DEFAULT_FROM_EMAIL or '',
                [user.email],
                msg.as_string(),
            )
        finally:
            connection.close()
    except smtplib.SMTPException:
        logger.exception("SMTP error sending password reset email to %s", user.email)
        raise
    except Exception:
        logger.exception("Unexpected error sending password reset email to %s", user.email)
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
