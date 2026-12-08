import logging
import re
import smtplib
import unicodedata
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import get_connection, send_mail
from django.db.models import F
from django.utils import timezone
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.constants import LEGAL_DOCUMENT_VERSIONS, TERMS_ACCEPTANCE_DOCUMENTS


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
        tenant.name_is_provisional = False
        tenant.save(update_fields=["name", "name_is_provisional"])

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
        logger.error("Error blacklisting refresh token")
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
        logger.error("SMTP error sending confirmation email")
        raise
    except Exception:
        logger.error("Unexpected error sending confirmation email")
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
        logger.error("SMTP error sending password reset email to user %s", user.pk)
        raise
    except Exception:
        logger.error("Unexpected error sending password reset email to user %s", user.pk)
        raise


def send_existing_registration_email(user) -> None:
    send_mail(
        subject="TerraCore: intento de registro con tu correo",
        message=(
            "Alguien intentó crear una cuenta con este correo. Tu cuenta no cambió. "
            "Si fuiste tú, inicia sesión o pide recuperar la contraseña o un nuevo código de confirmación. "
            "Si no fuiste tú, puedes ignorar este mensaje."
        ),
        from_email=None,
        recipient_list=[user.email],
        fail_silently=False,
    )


# "Último acceso" es la última vez que la persona usó la app, no solo la última
# contraseña escrita: una sesión de 180 días que solo se renueva nunca vuelve a
# pasar por el login. Se escribe en un login y, con este tope, en la actividad
# autenticada y en el refresh, para no sumar una escritura por petición.
LAST_LOGIN_THROTTLE = timedelta(minutes=15)


def touch_last_login(user, *, force=False, now=None) -> bool:
    """Marca `user.last_login`; devuelve si escribió.

    Con `force` (un login) siempre escribe. Sin él (actividad, refresh) solo si el
    valor guardado tiene más de `LAST_LOGIN_THROTTLE`, comparado contra el que ya
    trae el usuario en memoria: no cuesta una lectura extra. Usa `update()` para no
    tocar nada más de la fila, y nunca lanza: un fallo aquí no puede tumbar un login
    ni una petición.
    """
    now = now or timezone.now()
    last = getattr(user, "last_login", None)
    if not force and last is not None and now - last < LAST_LOGIN_THROTTLE:
        return False
    try:
        type(user).objects.filter(pk=user.pk).update(last_login=now)
        user.last_login = now
    except Exception:
        logger.exception("No se pudo actualizar last_login del usuario %s", user.pk)
        return False
    return True


def touch_last_login_from_refresh(refresh_token: str) -> None:
    """El refresh renueva la sesión de quien sigue usando la app: cuenta como acceso
    (con tope). El token ya lo validó el endpoint; aquí solo se lee `user_id`."""
    try:
        token = RefreshToken(refresh_token)
        user = get_user_model().objects.filter(pk=token["user_id"], is_active=True).first()
    except Exception:
        return
    if user is not None:
        touch_last_login(user)


# Cierre de sesiones al cambiar la contraseña. `User.session_version` sube en uno
# con cada cambio y cada JWT lleva el valor que había al emitirlo: el refresh lo
# recibe aquí o en el login, la rotación lo conserva y el access lo copia. Un
# token solo sirve mientras su valor coincide con el del usuario, así que el
# cambio deja sin efecto, en la misma escritura, todos los access y refresh
# anteriores. Es un contador y no una fecha contra `iat` porque `iat` va en
# segundos enteros: un token emitido en el mismo segundo que el cambio no se
# podría distinguir del par nuevo.
SESSION_VERSION_CLAIM = "session_version"
SESSION_CLOSED_MSG = "La sesión fue cerrada. Inicia sesión de nuevo."


def session_is_current(user, token) -> bool:
    """Si `token` (access o refresh ya validado) es de una sesión que sigue abierta.

    Un token emitido antes de que existiera el claim no lo trae y cuenta como 0,
    el valor con el que nace todo usuario: esas sesiones siguen sirviendo hasta el
    primer cambio de contraseña y se cierran con él, igual que las demás.
    """
    return token.get(SESSION_VERSION_CLAIM, 0) == user.session_version


def ensure_refresh_session_is_current(refresh_token: str) -> None:
    """Rechaza el refresh de una sesión cerrada, como si estuviera en la blacklist.

    Levanta `TokenError`, que `RefreshView` responde como cualquier otro refresh
    que ya no sirve (`401`, `code: "token_not_valid"`). También lo levanta si el
    usuario ya no existe: sin esto simplejwt lo buscaba con `get()` y respondía 500.
    """
    # `TokenError` si es inválido, venció o ya está en la blacklist.
    token = RefreshToken(refresh_token)
    user = get_user_model().objects.filter(pk=token.get("user_id")).only("session_version").first()
    if user is None or not session_is_current(user, token):
        raise TokenError(SESSION_CLOSED_MSG)


def set_new_password(user, raw_password: str) -> None:
    """Guarda la contraseña nueva de `user` y cierra todas sus sesiones.

    Es por donde pasa todo cambio de contraseña de la API: el del usuario con
    sesión iniciada y el del enlace del correo (recuperación e invitación). La
    contraseña y `session_version` van en un solo UPDATE: no hay un instante en
    que la contraseña sea la nueva y los tokens anteriores sigan sirviendo. Quien
    deba seguir dentro (el dispositivo que hizo el cambio) recibe un par nuevo
    con `generate_tokens_for_user`, emitido después de esta llamada.
    """
    user.set_password(raw_password)
    # La eligió el propio usuario: no hay nada temporal que obligarle a cambiar.
    user.must_change_password = False
    user.session_version = F("session_version") + 1
    user.save(update_fields=["password", "must_change_password", "session_version"])
    # El valor que quedó guardado, para los tokens que se emitan con este objeto.
    user.refresh_from_db(fields=["session_version"])


def record_login_location(user, **location):
    """Persiste una ubicación que el usuario autorizó compartir en su acceso."""
    from accounts.models import LoginLocation

    return LoginLocation.objects.create(user=user, tenant_id=user.tenant_id, **location)


def generate_tokens_for_user(user) -> dict:
    # Todo camino que entrega tokens (Google, confirmación de correo) es un login.
    touch_last_login(user, force=True)
    try:
        refresh = RefreshToken.for_user(user)
        refresh["tenant_id"] = str(user.tenant_id)
        refresh["role"] = user.role
        refresh[SESSION_VERSION_CLAIM] = user.session_version
        return {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        }
    except Exception:
        logger.error("Error generating tokens for user %s", user.pk)
        raise


# Aceptación de los textos legales. La casilla del cliente nombra los Términos y la
# Política de privacidad; aquí queda la constancia (cuándo y qué versiones) y la
# regla de a quién le falta. Las versiones viven en `accounts.constants`.
TERMS_REQUIRED_CODE = "terms_required"
TERMS_REQUIRED_MSG = "Debes aceptar los Términos y la Política de privacidad."


class TermsAcceptanceRequired(Exception):
    """Se intentó crear una cuenta sin la aceptación de los textos legales."""


def current_terms_versions() -> dict:
    """La versión vigente de cada documento que nombra la casilla de aceptación."""
    return {doc: LEGAL_DOCUMENT_VERSIONS[doc] for doc in TERMS_ACCEPTANCE_DOCUMENTS}


def terms_acceptance_fields(now=None) -> dict:
    """Los campos de `User` de una aceptación hecha ahora: para las altas, que
    nacen con ella (`register/`, cuenta nueva de `google/`)."""
    return {
        "terms_accepted_at": now or timezone.now(),
        "terms_versions": current_terms_versions(),
    }


def terms_acceptance_required(user) -> bool:
    """Si a `user` le falta aceptar los textos legales para seguir.

    Solo mira si existe una aceptación, no su versión: un texto que cambia no
    vuelve a pedirla. El personal interno (`is_staff`, consola) queda fuera.
    """
    return user.terms_accepted_at is None and not user.is_staff


def record_terms_acceptance(user) -> bool:
    """Deja constancia de que `user` aceptó ahora; devuelve si la escribió.

    Idempotente: si ya había una aceptación se conserva la primera (fecha y
    versiones). El `UPDATE` es condicional, así que dos peticiones a la vez
    tampoco la pisan.
    """
    written = (
        type(user)
        .objects.filter(pk=user.pk, terms_accepted_at__isnull=True)
        .update(**terms_acceptance_fields())
    )
    user.refresh_from_db(fields=["terms_accepted_at", "terms_versions"])
    return bool(written)


INVITATION_TTL_DAYS = 7


def send_invitation_email(user, token: str, invited_by=None) -> None:
    """Correo de invitación a un usuario recién creado por un admin.

    El enlace es el mismo de restablecer contraseña (`/reset-password?token=`),
    pero el texto dice que lo invitaron y vence en `INVITATION_TTL_DAYS` días.
    Levanta la excepción del envío: quien llama decide qué responder.
    """
    full_name = user.full_name or user.email
    name = _ascii_safe(full_name)
    tenant_name = _ascii_safe(user.tenant.name) if user.tenant else "TerraCore"
    inviter = ""
    if invited_by is not None:
        inviter = _ascii_safe(invited_by.full_name or invited_by.email)
    url = f"{settings.FRONTEND_URL}/reset-password?token={token}"
    who = f"{inviter} te invito" if inviter else "Te invitaron"
    text_body = (
        f"Hola {name},\n\n"
        f"{who} a {tenant_name} en TerraCore.\n"
        f"Crea tu contrasena para entrar:\n{url}\n\n"
        f"El enlace vence en {INVITATION_TTL_DAYS} dias.\n"
    )
    html_body = (
        f"<p>Hola {name},</p>"
        f"<p>{who} a <strong>{tenant_name}</strong> en TerraCore.</p>"
        f'<p><a href="{url}" style="background:#16a34a;color:#fff;padding:10px 20px;'
        f'border-radius:6px;text-decoration:none;font-weight:bold;">Crear mi contrasena</a></p>'
        f"<p>O copia este enlace:</p>"
        f"<pre>{url}</pre>"
        f"<p>El enlace vence en {INVITATION_TTL_DAYS} dias.</p>"
    )
    try:
        send_mail(
            subject="Te invitaron a TerraCore",
            message=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL or None,
            recipient_list=[user.email],
            html_message=html_body,
            fail_silently=False,
            # Timeout corto: la petición del admin espera este envío.
            connection=get_connection(timeout=settings.INVITATION_EMAIL_TIMEOUT),
        )
    except smtplib.SMTPException:
        logger.error("SMTP error sending invitation email to user %s", user.pk)
        raise
    except Exception:
        logger.error("Unexpected error sending invitation email to user %s", user.pk)
        raise


PEER_ADMIN_MSG = "No puedes modificar ni eliminar a otro administrador."


def changes_peer_admin_protected_fields(target, actor, data) -> bool:
    """True si `actor` intenta cambiar el rol o el estado de otro admin.

    Un admin no toca a otro admin (rol, estado ni baja); a sí mismo lo cubre
    la regla propia de la vista. Reenviar el valor que ya tiene no cuenta como
    cambio: el formulario reenvía todos los campos.
    """
    from accounts.models import User

    if target.pk == actor.pk or target.role != User.Role.ADMIN:
        return False
    for field in ("role", "is_active"):
        if field not in data:
            continue
        current = getattr(target, field)
        raw = data[field]
        if field == "is_active":
            raw = str(raw).strip().lower() in ("true", "1", "yes", "on")
        if raw != current:
            return True
    return False


def replace_avatar(user, content):
    """Guarda la foto nueva (o ninguna, con `content=None`) y borra el archivo anterior."""
    old_name = user.avatar.name if user.avatar else None
    if content is None:
        user.avatar = None
        user.save(update_fields=["avatar"])
    else:
        user.avatar.save(content.name, content, save=False)
        user.save(update_fields=["avatar"])
    if old_name and old_name != (user.avatar.name if user.avatar else None):
        try:
            user.avatar.storage.delete(old_name)
        except OSError:
            # The new photo is saved; a leftover file only costs disk space.
            logger.exception("Could not delete the previous avatar %s", old_name)
