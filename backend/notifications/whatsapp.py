"""Cliente mínimo de la WhatsApp Business Cloud API de Meta.

Aislado del resto del proyecto: no importa modelos ni conoce notificaciones.
Solo sabe normalizar un teléfono, enmascararlo para los logs y enviar un
mensaje de plantilla. Nunca escribe el token ni el número completo en un log.
"""

import hashlib
import hmac
import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

_PHONE_RE = re.compile(r"^\+([1-9][0-9]{0,2}) ([0-9]{6,14})$")
_TIMEOUT_SECONDS = 10
_GRAPH_URL = "https://graph.facebook.com"
# Meta rechaza variables con saltos de línea, tabuladores o más de 4 espacios
# seguidos, y limita el largo del cuerpo de la plantilla.
_PARAM_MAX_LENGTH = 400


class WhatsAppError(Exception):
    """Fallo al enviar. `retryable` dice si vale la pena reintentar."""

    def __init__(self, message, retryable=False, status_code=None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


def is_configured():
    """Envío posible solo con el interruptor activo y las dos credenciales."""
    return bool(
        settings.WHATSAPP_ENABLED
        and settings.WHATSAPP_ACCESS_TOKEN
        and settings.WHATSAPP_PHONE_NUMBER_ID
    )


def normalize_phone(phone):
    """`+57 3001234567` -> `+573001234567` (E.164), o `None` si no es válido."""
    match = _PHONE_RE.match((phone or "").strip())
    if not match:
        return None
    e164 = f"+{match.group(1)}{match.group(2)}"
    # E.164 admite como máximo 15 dígitos en total.
    return e164 if len(e164) <= 16 else None


def mask_phone(phone):
    """Deja el indicativo y los últimos 4 dígitos: `+57 ******4567`."""
    match = _PHONE_RE.match((phone or "").strip())
    if not match:
        return ""
    national = match.group(2)
    return f"+{match.group(1)} {'*' * max(len(national) - 4, 0)}{national[-4:]}"


def clean_param(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > _PARAM_MAX_LENGTH:
        text = text[: _PARAM_MAX_LENGTH - 1].rstrip() + "…"
    return text or "-"


def send_template(to_e164, template_name, params, language=None):
    """Envía un mensaje de plantilla a `to_e164`. Devuelve el id de Meta (`wamid`).

    Lanza `WhatsAppError`: `retryable=True` ante red, 429 o 5xx; `False` ante
    el resto de 4xx (token inválido, plantilla no aprobada, número sin
    WhatsApp), que reintentar no arregla.
    """
    if not is_configured():
        raise WhatsAppError("WhatsApp no está configurado.", retryable=False)

    url = (
        f"{_GRAPH_URL}/{settings.WHATSAPP_API_VERSION}/"
        f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    payload = {
        "messaging_product": "whatsapp",
        "to": to_e164.lstrip("+"),
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": language or settings.WHATSAPP_TEMPLATE_LANGUAGE},
            "components": [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": clean_param(p)} for p in params],
                }
            ],
        },
    }
    headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        # Solo la clase: el mensaje de la excepción puede traer la URL completa.
        raise WhatsAppError(
            f"Error de red al llamar a WhatsApp ({type(exc).__name__}).", retryable=True
        ) from None

    if response.status_code >= 400:
        code = None
        try:
            code = (response.json().get("error") or {}).get("code")
        except ValueError:
            pass
        retryable = response.status_code == 429 or response.status_code >= 500
        raise WhatsAppError(
            f"WhatsApp respondió {response.status_code} (código Meta {code}).",
            retryable=retryable,
            status_code=response.status_code,
        )

    try:
        return response.json()["messages"][0]["id"]
    except ValueError, KeyError, IndexError, TypeError:
        raise WhatsAppError("Respuesta inesperada de WhatsApp.", retryable=False) from None


def verify_webhook_challenge(mode, token, challenge):
    """Valida el reto `GET` de Meta (`hub.mode`, `hub.verify_token`, `hub.challenge`).

    Devuelve `str(challenge)` si coincide con `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, o
    `None` en cualquier otro caso (falla cerrado si el token no está configurado).
    """
    expected = (getattr(settings, "WHATSAPP_WEBHOOK_VERIFY_TOKEN", "") or "").strip()
    if (
        not expected
        or mode != "subscribe"
        or not token
        or challenge is None
        or not hmac.compare_digest(str(token), expected)
    ):
        return None
    return str(challenge)


def verify_webhook_signature(signature_header, raw_body):
    """Valida la cabecera `X-Hub-Signature-256` (`sha256=<hex>`) con `WHATSAPP_APP_SECRET`.

    Falla cerrado si `WHATSAPP_APP_SECRET` no está configurado o la firma no coincide.
    """
    secret = (getattr(settings, "WHATSAPP_APP_SECRET", "") or "").strip()
    header = str(signature_header or "")
    if not secret or not header.startswith("sha256="):
        return False
    expected = (
        "sha256="
        + hmac.new(secret.encode("utf-8"), bytes(raw_body or b""), hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(header, expected)
