"""
Custom DRF exception handler.

Every error response that leaves the API has exactly this shape:

    {
        "detail": "Mensaje claro en español para el usuario.",   ← ALWAYS present
        "errors": {                                               ← ONLY for field-level errors
            "email": ["El email ya está registrado."],
            "password": ["Debe tener al menos 10 caracteres."]
        },
        # Optional extra context keys (plan limits, stock, etc.):
        "available": 5.0,
        "requested": 10.0,
        ...
    }

The handler:
  - Replaces the default texts of DRF, simplejwt and Django (English, or the
    machine Spanish of their catalogs) with the contract's own messages.
  - Wraps field-level validation errors under "errors" and adds a human "detail".
  - Puts the reason of a plan restriction in "detail", with its context next to it.
  - Collapses nested "errors" / rogue "error" keys to the standard shape.

`not_found` and `server_error` (`handler404` / `handler500` in config/urls.py)
give the same contract to what never reaches a DRF view under /api/.
"""

import logging

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, JsonResponse
from django.views import defaults
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework_simplejwt.exceptions import InvalidToken

from core.permissions import ModuleNotAvailableError

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Mensajes propios para los textos por defecto de DRF, simplejwt y Django
# ─────────────────────────────────────────────────────────────────────────────
# Se eligen por la clase de la excepción, no por su texto: con
# `LANGUAGE_CODE = "es-co"` esos textos ya llegan traducidos por sus catálogos
# ("Usted no tiene permiso...", "Solicitud fue regulada (throttled)..."), así
# que una tabla con las frases en inglés como clave nunca coincidía.
NOT_FOUND_MSG = "El recurso solicitado no existe."
PERMISSION_DENIED_MSG = "No tienes permiso para realizar esta acción."
INTERNAL_ERROR_MSG = "Ocurrió un error interno. Por favor intenta de nuevo más tarde."
# El mismo texto con que nginx responde su propio 429 (nginx.*.conf).
THROTTLED_MSG = "Demasiados intentos. Espera un momento e intenta de nuevo."

# Excepciones cuyo texto arma siempre la librería (con el tipo de contenido, la
# espera, el error del parser o el motivo del token dentro). Ningún código
# propio las lanza con un mensaje suyo, así que se reemplaza siempre, con una
# excepción: la sesión cerrada por un cambio de contraseña (`_is_closed_session`).
# El orden importa: la subclase va antes que su base.
_LIBRARY_MESSAGES = (
    (InvalidToken, "Tu sesión expiró. Inicia sesión de nuevo."),
    (exceptions.NotAuthenticated, "Debes iniciar sesión para acceder a este recurso."),
    (exceptions.AuthenticationFailed, "Tu sesión no es válida. Inicia sesión de nuevo."),
    (exceptions.Throttled, THROTTLED_MSG),
    (
        exceptions.ParseError,
        "No pudimos leer los datos que enviaste. Revisa el formato e intenta de nuevo.",
    ),
    (
        exceptions.UnsupportedMediaType,
        "El tipo de contenido que enviaste no es compatible con este endpoint.",
    ),
    (
        exceptions.NotAcceptable,
        "El formato de respuesta que pides no está disponible en este endpoint.",
    ),
)

# Excepciones que el código propio también lanza con su mensaje
# (`raise NotFound("El lote no existe o ya fue eliminado.")`): ese se respeta y
# solo se reemplaza el texto por defecto de la clase.
_DEFAULT_MESSAGES = (
    (exceptions.PermissionDenied, PERMISSION_DENIED_MSG),
    (exceptions.NotFound, NOT_FOUND_MSG),
    (exceptions.APIException, INTERNAL_ERROR_MSG),
)

# Message shown when there are field-level errors with no global message
_FIELD_ERROR_SUMMARY = (
    "Hay errores en los campos enviados. Revisa la información e intenta de nuevo."
)

# Keys that carry a single top-level message, not field errors
_TOP_LEVEL_KEYS = {"non_field_errors", "error", "detail"}


def _flatten(value) -> str:
    """Convert ErrorDetail / list / anything to a clean string."""
    if isinstance(value, list):
        parts = [str(v) for v in value if str(v)]
        return " ".join(parts)
    return str(value)


def _has_default_detail(exc) -> bool:
    """La excepción llegó con el texto por defecto de su clase, no con uno propio."""
    return isinstance(exc.detail, exceptions.ErrorDetail) and str(exc.detail) == str(
        exc.default_detail
    )


def _is_closed_session(exc) -> bool:
    """El 401 de una sesión que cerró un cambio de contraseña.

    Viaja en un `InvalidToken` de simplejwt, pero con un mensaje propio
    (`accounts.services.SESSION_CLOSED_MSG`) que dice lo que pasó: la sesión no
    venció, se cerró. Ese se respeta.
    """
    from accounts.services import SESSION_CLOSED_MSG

    detail = exc.detail.get("detail") if isinstance(exc.detail, dict) else exc.detail
    return str(detail) == SESSION_CLOSED_MSG


def _own_message(exc, context) -> str | None:
    """El mensaje del contrato para una excepción cuyo texto no es nuestro.

    None cuando el texto ya lo escribió el código propio (o es un error de
    validación, que tiene su propia forma) y hay que dejarlo como está.
    """
    if isinstance(exc, Http404):
        # `get_object_or_404` escribe "No Animal matches the given query.": en
        # inglés y con el nombre del modelo.
        return NOT_FOUND_MSG
    if isinstance(exc, DjangoPermissionDenied):
        return None if exc.args else PERMISSION_DENIED_MSG
    if not isinstance(exc, exceptions.APIException):
        return None
    if isinstance(exc, exceptions.ValidationError):
        return None
    if isinstance(exc, exceptions.MethodNotAllowed):
        method = getattr((context or {}).get("request"), "method", None)
        if not method:
            return "Este método no está permitido en este endpoint."
        return f"El método {method} no está permitido en este endpoint."
    if isinstance(exc, InvalidToken) and _is_closed_session(exc):
        return None
    for exception_class, message in _LIBRARY_MESSAGES:
        if isinstance(exc, exception_class):
            return message
    if _has_default_detail(exc):
        for exception_class, message in _DEFAULT_MESSAGES:
            if isinstance(exc, exception_class):
                return message
    return None


def custom_exception_handler(exc, context):
    """Normalize every DRF exception into a consistent JSON shape."""
    response = drf_exception_handler(exc, context)
    if response is None:
        logger.error("Unhandled exception in API view (%s)", type(exc).__name__)
        return Response(
            {"detail": INTERNAL_ERROR_MSG},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    # ── Restricción de plan ───────────────────────────────────────────────
    # El motivo en `detail` y el contexto al mismo nivel, como el resto de
    # errores de negocio (docs/API.md, Caso 4).
    if isinstance(exc, ModuleNotAvailableError):
        response.data = {
            "detail": str(exc.detail),
            "code": exc.default_code,
            **exc.context,
        }
        return response

    # ── Texto por defecto de la librería ──────────────────────────────────
    # Solo cambia el cuerpo: el código HTTP y las cabeceras que puso DRF
    # (`Retry-After`, `WWW-Authenticate`) quedan como estaban.
    own_message = _own_message(exc, context)
    if own_message is not None:
        body = {"detail": own_message}
        # simplejwt acompaña su error con un `code` estable (`token_not_valid`),
        # que se conserva. Su lista `messages` no: repite el motivo en inglés
        # con el nombre interno de la clase del token.
        code = response.data.get("code") if isinstance(response.data, dict) else None
        if isinstance(code, str):
            body["code"] = str(code)
        response.data = body
        return response

    data = response.data

    # ── Root is a list ────────────────────────────────────────────────────
    if isinstance(data, list):
        response.data = {"detail": _flatten(data)}
        return response

    if not isinstance(data, dict):
        response.data = {"detail": str(data)}
        return response

    # ── "detail" already present ──────────────────────────────────────────
    if "detail" in data:
        detail_val = data["detail"]

        # Un `detail` que el código propio armó como objeto se deja como está.
        if isinstance(detail_val, dict):
            return response

        # Normalize to a plain string
        data["detail"] = _flatten(detail_val)
        return response

    # ── Field-level errors (dict without "detail") ────────────────────────
    # DRF shapes these as: {"field": ["msg"], "non_field_errors": ["msg"]}
    errors: dict[str, list[str]] = {}
    top_msgs: list[str] = []

    for key, value in data.items():
        if key in ("non_field_errors", "error"):
            # Treat as top-level message, not a field error
            msg = _flatten(value)
            if msg:
                top_msgs.append(msg)
        else:
            # Genuine field error
            if isinstance(value, dict):
                errors[key] = value
            elif isinstance(value, list):
                errors[key] = [str(v) for v in value if str(v)]
            else:
                errors[key] = [str(value)]

    combined_top = " ".join(top_msgs) if top_msgs else None

    # Sede obligatoria: el mensaje por campo ya dice qué hacer, así que sube también
    # a `detail` en vez del resumen genérico (el cliente muestra `detail`).
    from facilities.services import FACILITY_REQUIRED_MSG

    if not combined_top and FACILITY_REQUIRED_MSG in errors.get("facility", []):
        combined_top = FACILITY_REQUIRED_MSG

    if errors:
        response.data = {
            "detail": combined_top or _FIELD_ERROR_SUMMARY,
            "errors": errors,
        }
    elif combined_top:
        response.data = {"detail": combined_top}

    return response


# ─────────────────────────────────────────────────────────────────────────────
# Fuera de DRF: handler404 y handler500 (config/urls.py)
# ─────────────────────────────────────────────────────────────────────────────
# Una ruta que no existe, o un error que salta antes o fuera de una vista de DRF
# (un middleware, una vista de Django), no pasa por `custom_exception_handler` y
# respondía con la página HTML de Django. Bajo /api/ responde con el contrato;
# el admin (`/lw-console/`) y el panel interno (`/console/`) son sitios HTML y
# conservan sus páginas. Django solo llama a estos handlers con `DEBUG = False`,
# que es lo que fijan production.py y staging.py; con `DEBUG = True` (solo
# local) muestra sus páginas técnicas.


def _is_api_request(request) -> bool:
    return request.path.startswith("/api/")


def not_found(request, exception):
    """`handler404`. No repite la ruta pedida ni el motivo de la excepción."""
    if _is_api_request(request):
        return JsonResponse({"detail": NOT_FOUND_MSG}, status=404)
    return defaults.page_not_found(request, exception)


def server_error(request):
    """`handler500`. La traza queda en el log (`django.request`), nunca en la respuesta."""
    if _is_api_request(request):
        return JsonResponse({"detail": INTERNAL_ERROR_MSG}, status=500)
    return defaults.server_error(request)
