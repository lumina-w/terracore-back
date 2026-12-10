import logging
import re
import uuid

from django.http import JsonResponse
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

logger = logging.getLogger(__name__)


class TenantMiddleware:
    """Resuelve `request.tenant` a partir del JWT.

    Un tenant inactivo (`Tenant.active=False`, hoy solo se pone a mano desde el
    admin) no llega a las vistas con `request.tenant=None`: eso
    hacía que `billing/status/` fallara con 500 y que `auth/users/` filtrara por
    `tenant IS NULL`, que son los usuarios sin tenant (staff). Falla cerrado:
    responde 403 con un `detail` claro, salvo en las rutas que la cuenta
    necesita para entender qué le pasa y reactivarse.

    Un JWT válido sin claim `tenant_id`, o con uno que no corresponde al
    usuario, responde 401 fuera de `PUBLIC_PATHS` por la misma razón.
    """

    # Rutas de una cuenta con tenant inactivo que siguen pasando, con
    # `request.tenant` apuntando a ese tenant.
    INACTIVE_TENANT_READ_PATHS = frozenset(
        {
            # El cliente lee aquí `active` y `billing_status` para explicarle al
            # usuario por qué no ve nada.
            "/api/v1/billing/status/",
            "/api/v1/auth/users/me/",
        }
    )
    # Públicas: no dependen del tenant, aunque llegue un token viejo o malo.
    PUBLIC_PATHS = frozenset(
        {
            "/api/v1/auth/login/",
            "/api/v1/auth/register/",
            "/api/v1/auth/refresh/",
            "/api/v1/auth/confirm-email/",
            "/api/v1/auth/resend-confirmation/",
            "/api/v1/auth/google/",
            "/api/v1/auth/forgot-password/",
            "/api/v1/auth/reset-password/",
            "/api/v1/billing/webhook/",
            "/api/v1/notifications/whatsapp/webhook/",
            "/api/v1/health/",
            "/api/v1/waitlist/",
            # Se autentica con el propio refresh token, no con el access.
            "/api/v1/auth/logout/",
        }
    )
    # Product catalog read by the landing, the guide and the app, signed in or not.
    PUBLIC_PREFIXES = ("/api/v1/public/",)
    INACTIVE_TENANT_WRITE_PATHS = PUBLIC_PATHS | frozenset(
        {
            # De la cuenta del usuario, no de los datos del tenant.
            "/api/v1/auth/users/me/change-password/",
            "/api/v1/auth/users/me/accept-terms/",
            # Activar una licencia es lo que vuelve a poner `active=True`.
            "/api/v1/billing/activate/",
        }
    )
    SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

    def __init__(self, get_response):
        self.get_response = get_response
        self._jwt_auth = JWTAuthentication()

    def _inactive_tenant_allowed(self, request):
        if request.path in self.INACTIVE_TENANT_WRITE_PATHS:
            return True
        return request.path in self.INACTIVE_TENANT_READ_PATHS and request.method in (
            self.SAFE_METHODS
        )

    @staticmethod
    def _invalid_token_response():
        return JsonResponse(
            {
                "detail": "Tu sesión no es válida. Inicia sesión de nuevo.",
                "code": "token_not_valid",
            },
            status=401,
        )

    @staticmethod
    def _resolve_user(user_id, tenant_id):
        """El usuario activo que el token dice ser, dentro del tenant que el
        token dice. None si el par no existe o si alguno de los dos ids no es un
        UUID: `filter(pk="x")` lanza ValidationError, que antes llegaba como 500."""
        from accounts.models import User

        try:
            user_uuid = uuid.UUID(str(user_id))
            tenant_uuid = uuid.UUID(str(tenant_id))
        except ValueError, TypeError, AttributeError:
            logger.warning("Malformed tenant_id or user_id in JWT payload")
            return None
        return (
            User.objects.select_related("tenant")
            .filter(pk=user_uuid, tenant_id=tenant_uuid, is_active=True)
            .first()
        )

    def __call__(self, request):
        request.tenant = None
        request.authenticated_user = None
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if auth_header.startswith("Bearer "):
            try:
                validated = self._jwt_auth.get_validated_token(
                    self._jwt_auth.get_raw_token(self._jwt_auth.get_header(request))
                )
            except InvalidToken, TokenError:
                # Expected for expired/invalid tokens — not an error
                logger.debug("JWT validation failed in TenantMiddleware")
                validated = None
            if validated is not None:
                user = None
                if "tenant_id" in validated:
                    user = self._resolve_user(validated.get("user_id"), validated.get("tenant_id"))
                if user is not None:
                    from accounts.services import session_is_current

                    # Un token de antes de un cambio de contraseña es de una sesión
                    # cerrada: tampoco resuelve tenant, para que responda el 401 de
                    # abajo y no el 403 de cuenta inactiva o de solo lectura.
                    if not session_is_current(user, validated):
                        user = None
                if user is None:
                    # Token firmado sin claim `tenant_id`, o cuyo tenant no es un
                    # UUID, no existe o no es el del usuario: es una credencial
                    # mala, no un tenant "sin identificar". Falla cerrado con 401
                    # en vez de seguir con `request.tenant=None`, que en
                    # `auth/users/` listaba los usuarios sin tenant. Todo camino
                    # que emite tokens pone el claim (login, register,
                    # confirm-email, google; refresh lo copia). Un staff sin
                    # tenant no tiene JWT utilizable (login lo rechaza y los
                    # demás escriben `tenant_id="None"`, que ya caía aquí): abre
                    # schema/docs/redoc con la sesión de /lw-console/, que no
                    # manda Bearer y no pasa por este bloque.
                    if request.path not in self.PUBLIC_PATHS and not request.path.startswith(
                        self.PUBLIC_PREFIXES
                    ):
                        return self._invalid_token_response()
                else:
                    request.authenticated_user = user
                    tenant = user.tenant
                    if tenant.active or self._inactive_tenant_allowed(request):
                        request.tenant = tenant
                    else:
                        return JsonResponse(
                            {
                                "detail": (
                                    "Tu cuenta está inactiva. Activa una licencia "
                                    "o escríbenos para recuperar el acceso."
                                ),
                                "code": "tenant_inactive",
                            },
                            status=403,
                        )
        return self.get_response(request)


# Un id de `exports/urls.py` (`<uuid:pk>`), con la misma forma que acepta Django.
_EXPORT_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


class TrialExpiredMiddleware:
    """Blocks write requests when billing_status is past_due/cancelled or trial has expired.

    Una cuenta morosa o cancelada conserva además el flujo de exportación
    (`EXPORT_FLOW_ROUTES`): está en solo lectura para que deje de usar el
    servicio sin pagar, no para retenerle los datos.
    """

    WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
    EXEMPT_PATHS = frozenset(
        {
            "/api/v1/auth/login/",
            "/api/v1/auth/register/",
            "/api/v1/auth/refresh/",
            "/api/v1/auth/confirm-email/",
            "/api/v1/auth/resend-confirmation/",
            "/api/v1/auth/google/",
            "/api/v1/auth/forgot-password/",
            "/api/v1/auth/reset-password/",
            "/api/v1/auth/logout/",
            "/api/v1/auth/users/me/change-password/",
            # Aceptar los Términos es de la persona, no del tenant: una cuenta de
            # solo lectura también tiene que poder pasar esa pantalla.
            "/api/v1/auth/users/me/accept-terms/",
            "/api/v1/billing/activate/",
            "/api/v1/billing/payment-method/",
            # Un moroso tiene que poder cancelar para dejar de acumular cobros, y
            # revocar esa cancelación si se pone al día.
            "/api/v1/billing/cancel/",
            "/api/v1/billing/webhook/",
            "/api/v1/notifications/whatsapp/webhook/",
            "/api/v1/health/",
            "/api/v1/waitlist/",
        }
    )
    # Las cuatro escrituras del flujo de exportación (`exports/urls.py`), cada
    # una con su método: pedir, aprobar, rechazar y consumir. Son el registro de
    # quién pidió y quién aprobó, no escriben datos de la operación: el CSV lo
    # arma el cliente con lo que ya puede leer. Pasar este middleware no abre
    # nada más: cada vista sigue exigiendo el plan (Semilla no exporta) y el
    # rol, y consumir sigue exigiendo una solicitud aprobada por un admin.
    EXPORT_FLOW_ROUTES = (
        ("POST", re.compile(r"/api/v1/exports/request/")),
        ("PATCH", re.compile(rf"/api/v1/exports/{_EXPORT_ID}/(?:approve|reject)/")),
        ("POST", re.compile(rf"/api/v1/exports/{_EXPORT_ID}/consume/")),
    )
    # Estados de solo lectura que conservan ese flujo: una suscripción que
    # dejó de pagarse o que ya se canceló. Una prueba vencida sin tarjeta no:
    # nunca hubo suscripción (docs/API.md, "Exportar en solo lectura").
    EXPORT_FLOW_STATUSES = frozenset({"past_due", "cancelled"})

    def __init__(self, get_response):
        self.get_response = get_response

    def _is_export_flow(self, request):
        return any(
            request.method == method and pattern.fullmatch(request.path)
            for method, pattern in self.EXPORT_FLOW_ROUTES
        )

    def __call__(self, request):
        if request.method in self.WRITE_METHODS and request.path not in self.EXEMPT_PATHS:
            tenant = getattr(request, "tenant", None)
            user = getattr(request, "authenticated_user", None)
            if tenant and user:
                from django.utils import timezone as tz

                billing_status = tenant.billing_status
                trial_ends_at = tenant.trial_ends_at

                blocked = billing_status in ("past_due", "cancelled")
                if (
                    not blocked
                    and billing_status == "trial"
                    and trial_ends_at is not None
                    and tz.now() > trial_ends_at
                ):
                    blocked = True

                if (
                    blocked
                    and billing_status in self.EXPORT_FLOW_STATUSES
                    and self._is_export_flow(request)
                ):
                    blocked = False

                if blocked:
                    return JsonResponse(
                        {
                            "detail": (
                                "Tu acceso es de solo lectura. "
                                "Actualiza tu método de pago para continuar."
                            ),
                            "billing_status": billing_status,
                        },
                        status=403,
                    )
        return self.get_response(request)
