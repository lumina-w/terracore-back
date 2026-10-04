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
  - Translates DRF's default English messages to Spanish.
  - Wraps field-level validation errors under "errors" and adds a human "detail".
  - Passes through ModuleNotAvailableError complex "detail" dicts as-is.
  - Collapses nested "errors" / rogue "error" keys to the standard shape.
"""

import logging

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Translation table: DRF English default → Spanish
# ─────────────────────────────────────────────────────────────────────────────
_TRANSLATIONS: dict[str, str] = {
    # Authentication
    "Authentication credentials were not provided.": (
        "Debes iniciar sesión para acceder a este recurso."
    ),
    "User not found": "Usuario no encontrado.",
    "Token is invalid or expired": "Tu sesión expiró. Inicia sesión de nuevo.",
    "Token is blacklisted": "La sesión fue cerrada. Inicia sesión de nuevo.",
    "Given token not valid for any token type": ("Token inválido. Inicia sesión de nuevo."),
    "No active account found with the given credentials": ("Email o contraseña incorrectos."),
    # Permissions
    "You do not have permission to perform this action.": (
        "No tienes permiso para realizar esta acción."
    ),
    # Not found
    "Not found.": "El recurso solicitado no existe.",
    # Methods
    'Method "GET" not allowed.': "El método GET no está permitido en este endpoint.",
    'Method "POST" not allowed.': "El método POST no está permitido en este endpoint.",
    'Method "PUT" not allowed.': "El método PUT no está permitido en este endpoint.",
    'Method "PATCH" not allowed.': "El método PATCH no está permitido en este endpoint.",
    'Method "DELETE" not allowed.': "El método DELETE no está permitido en este endpoint.",
    # Throttling
    "Request was throttled.": (
        "Demasiadas solicitudes en poco tiempo. Espera un momento antes de intentar de nuevo."
    ),
}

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


def _translate(msg: str) -> str:
    return _TRANSLATIONS.get(msg, msg)


def custom_exception_handler(exc, context):
    """Normalize every DRF exception into a consistent JSON shape."""
    response = drf_exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled exception in API view", exc_info=exc)
        return Response(
            {"detail": "Ocurrió un error interno. Por favor intenta de nuevo más tarde."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    data = response.data

    # ── Root is a list ────────────────────────────────────────────────────
    if isinstance(data, list):
        response.data = {"detail": _translate(_flatten(data))}
        return response

    if not isinstance(data, dict):
        response.data = {"detail": _translate(str(data))}
        return response

    # ── "detail" already present ──────────────────────────────────────────
    if "detail" in data:
        detail_val = data["detail"]

        # ModuleNotAvailableError passes a dict as detail (plan info, upgrade URL…)
        # The frontend uses those keys — keep them untouched.
        if isinstance(detail_val, dict):
            return response

        # Normalize to a plain translated string
        data["detail"] = _translate(_flatten(detail_val))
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

    combined_top = _translate(" ".join(top_msgs)) if top_msgs else None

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
