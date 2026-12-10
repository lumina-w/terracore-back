"""Cliente HTTP de Wompi: aquí vive todo lo que habla con su API.

Lo que se cobra, cuándo y qué le pasa al tenant lo decide `billing/services.py`.
Este módulo solo arma las peticiones tal como las describe la documentación de
Wompi (docs.wompi.co, leída el 2026-11-12) y traduce sus errores.

Provider error values and exception text are not logged.
"""

import hashlib
import hmac
import json
import logging
import time
from urllib.parse import quote

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

PLAN_AMOUNTS_CENTS = {
    "semilla": 250_000_000,
    "profesional": 500_000_000,
    "enterprise": 1_000_000_000,
}

CURRENCY = "COP"
REQUEST_TIMEOUT_SECONDS = 30

# Único estado en que una fuente de pago se puede cobrar. Los demás que
# documenta Wompi: PENDING (autenticación 3-D Secure en curso), DECLINED, ERROR
# y VOIDED.
PAYMENT_SOURCE_AVAILABLE = "AVAILABLE"

# Marcador fijo del log cuando el fallo es de nuestra integración (ver
# `WompiIntegrationError`): es lo que ops busca o alerta en los logs.
MISCONFIGURED_LOG_MARKER = "BILLING_WOMPI_MISCONFIGURED"


class WompiError(RuntimeError):
    """Wompi no respondió, o respondió con un error HTTP.

    `status_code` es el de la respuesta (None si no hubo respuesta) y
    `error_type` el `error.type` de su cuerpo (`INPUT_VALIDATION_ERROR`,
    `NOT_FOUND_ERROR`, `UNPROCESSABLE`...), vacío si no vino.
    """

    def __init__(self, message, *, status_code=None, error_type=""):
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type


class WompiIntegrationError(WompiError):
    """El fallo es de nuestra integración, no del cliente ni de su tarjeta.

    Tres casos:

    - falta una llave o un secreto en el entorno: no se envía nada a Wompi;
    - Wompi responde 401 (`INVALID_ACCESS_TOKEN`): la llave privada no es
      válida o es de otro ambiente;
    - al crear una transacción, Wompi responde 422 `INPUT_VALIDATION_ERROR`:
      rechazó un campo que arma el servidor (la firma calculada con un secreto
      de integridad equivocado, por ejemplo). Una tarjeta rechazada no llega
      así: es una transacción creada que termina en DECLINED.

    Quien cobra no debe castigar al tenant por esto: ni pago fallido ni moroso.
    Se registra con `MISCONFIGURED_LOG_MARKER` y se reintenta en la corrida
    siguiente (ver `services.process_charge`).
    """


# Plans sold "a la medida": the price agreed with each customer lives on the tenant.
CUSTOM_PRICED_PLANS = frozenset({"enterprise"})


def expected_environment() -> str:
    """The `environment` a genuine event carries for the keys in use: Wompi's
    sandbox sends `test`, production sends `prod`."""
    return "test" if "sandbox" in settings.WOMPI_BASE_URL else "prod"


def get_plan_amount_cents(plan: str) -> int:
    return PLAN_AMOUNTS_CENTS[plan]


def tenant_amount_cents(tenant) -> int:
    """What the tenant is charged per period: its agreed price on a custom-priced
    plan, the plan's list price otherwise."""
    if tenant.plan in CUSTOM_PRICED_PLANS and tenant.custom_price_cents:
        return tenant.custom_price_cents
    return PLAN_AMOUNTS_CENTS[tenant.plan]


def _get_admin_email(tenant) -> str:
    from accounts.models import User

    user = (
        User.objects.filter(tenant=tenant, role=User.Role.ADMIN, is_active=True)
        .order_by("date_joined")
        .first()
    )
    return user.email if user else ""


def _error_summary(response) -> tuple[str, str]:
    """(`error.type`, resumen para el log) del cuerpo de un error de Wompi."""
    try:
        error = response.json().get("error")
    except Exception:
        logger.error("Wompi returned an invalid JSON error response")
        return "", ""
    if not isinstance(error, dict):
        return "", ""
    allowed_types = {
        "INPUT_VALIDATION_ERROR",
        "NOT_FOUND_ERROR",
        "UNPROCESSABLE",
        "INVALID_ACCESS_TOKEN",
    }
    raw_type = error.get("type")
    error_type = raw_type if isinstance(raw_type, str) and raw_type in allowed_types else ""
    messages = error.get("messages")
    allowed_fields = {
        "token",
        "acceptance_token",
        "accept_personal_auth",
        "signature",
        "amount_in_cents",
        "currency",
        "reference",
    }
    fields = sorted(allowed_fields.intersection(messages)) if isinstance(messages, dict) else []
    return error_type, json.dumps({"type": error_type, "fields": fields, "details": "[redactado]"})


def _require_settings(*names: str) -> None:
    """Falla cerrado: sin estas variables no sale ninguna petición a Wompi."""
    missing = [name for name in names if not getattr(settings, name, "")]
    if missing:
        logger.critical(
            "[%s] falta %s en el entorno: no se envía nada a Wompi",
            MISCONFIGURED_LOG_MARKER,
            ", ".join(missing),
        )
        raise WompiIntegrationError(f"Wompi sin configurar: falta {', '.join(missing)}")


def ensure_can_charge() -> None:
    """Lo que un cobro necesita de nuestro lado: llave privada y secreto de integridad.

    `services.process_charge` lo llama antes de abrir el pago, para que una
    variable faltante no deje un pago fallido ni un tenant moroso.
    """
    _require_settings("WOMPI_PRIVATE_KEY", "WOMPI_INTEGRITY_SECRET")


def integrity_signature(reference: str, amount_in_cents: int, currency: str = CURRENCY) -> str:
    """Firma de integridad de una transacción.

    SHA256 en hexadecimal de `<referencia><monto en centavos><moneda><secreto
    de integridad>`, en ese orden y sin separadores.

    Ref: https://docs.wompi.co/docs/colombia/widget-checkout-web/ (Paso 3)
    """
    _require_settings("WOMPI_INTEGRITY_SECRET")
    raw = f"{reference}{amount_in_cents}{currency}{settings.WOMPI_INTEGRITY_SECRET}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _request(method: str, path: str, payload: dict | None = None) -> dict:
    """Petición autenticada con la llave privada. Devuelve el `data` de la respuesta.

    `path` puede llevar el id de una transacción o de una fuente de pago, que
    no son secretos y sí hacen falta en el log.
    """
    _require_settings("WOMPI_PRIVATE_KEY")
    url = f"{settings.WOMPI_BASE_URL}{path}"
    headers = {
        "Authorization": f"Bearer {settings.WOMPI_PRIVATE_KEY}",
        "Content-Type": "application/json",
    }
    try:
        if method == "POST":
            resp = requests.post(
                url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
            )
        elif method == "PUT":
            resp = requests.put(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        else:
            resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        body = resp.json()
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        error_type, summary = _error_summary(exc.response) if exc.response is not None else ("", "")
        if status_code == 401:
            logger.critical(
                "[%s] Wompi rejected the private key for %s: %s",
                MISCONFIGURED_LOG_MARKER,
                method,
                summary,
            )
            raise WompiIntegrationError(
                f"Wompi error 401: {summary}", status_code=401, error_type=error_type
            ) from None
        logger.error("Wompi %s HTTP %s: %s", method, status_code, summary)
        raise WompiError(
            f"Wompi error {status_code}: {summary}", status_code=status_code, error_type=error_type
        ) from None
    except Exception as exc:
        logger.error("Wompi %s unexpected error (%s)", method, type(exc).__name__)
        raise WompiError(f"Wompi connection error: {type(exc).__name__}") from None

    data = body.get("data") if isinstance(body, dict) else None
    return data if isinstance(data, dict) else {}


def create_payment_source(
    tenant, card_token: str, acceptance_token: str, accept_personal_auth: str
) -> dict:
    """Crea la fuente de pago de una tarjeta ya tokenizada (`POST /payment_sources`).

    Un token de tarjeta no se puede usar más de dos veces: para cobrar cada mes
    la misma tarjeta Wompi pide una fuente de pago. Se crea con la llave
    privada, el correo del pagador y los dos tokens de aceptación que el
    pagador aceptó en pantalla (términos de Wompi y autorización de datos
    personales, este último obligatorio en Colombia).

    Devuelve el `data` de Wompi: `id` (entero) y `status`. Solo `AVAILABLE` se
    puede cobrar; decidir qué hacer con los demás es de `services`.

    Ref: https://docs.wompi.co/docs/colombia/fuentes-de-pago/ (Paso 2)
    """
    payload = {
        "type": "CARD",
        "token": card_token,
        "customer_email": _get_admin_email(tenant),
        "acceptance_token": acceptance_token,
        "accept_personal_auth": accept_personal_auth,
    }
    return _request("POST", "/payment_sources", payload)


def charge_payment_source(tenant, payment_method, amount_in_cents: int, reference: str) -> dict:
    """Cobra la fuente de pago del tenant (`POST /transactions`).

    `recurrent: true` porque es un cobro periódico del mismo monto con la
    tarjeta que el titular autorizó guardar (Credential On File). Va con una
    cuota: es una suscripción mensual.

    No lleva tokens de aceptación: el pagador los aceptó al registrar la
    tarjeta y en un cobro automático no hay nadie que acepte nada. Los
    ejemplos de fuentes de pago de la documentación tampoco los mandan, pero su
    tabla de parámetros de `POST /transactions` sí lista `acceptance_token`
    como obligatorio. Queda por confirmar en sandbox; si Wompi lo exige, la
    respuesta es un 422 y el cobro no castiga al tenant (ver abajo).

    Devuelve el `data` de la transacción (`id`, `status`). Una transacción
    recién creada llega siempre en PENDING: el resultado final lo traen el
    webhook o `get_transaction`.

    Ref: https://docs.wompi.co/docs/colombia/fuentes-de-pago/ (Paso 3)
    """
    ensure_can_charge()
    payload = {
        "amount_in_cents": amount_in_cents,
        "currency": CURRENCY,
        "signature": integrity_signature(reference, amount_in_cents, CURRENCY),
        "customer_email": _get_admin_email(tenant),
        "payment_method": {"installments": 1},
        "reference": reference,
        "payment_source_id": payment_method.wompi_payment_source_id,
        "recurrent": True,
    }
    try:
        return _request("POST", "/transactions", payload)
    except WompiIntegrationError:
        raise
    except WompiError as exc:
        if exc.status_code == 422 and exc.error_type == "INPUT_VALIDATION_ERROR":
            # Todo el cuerpo lo arma el servidor: si Wompi rechaza un campo, el
            # problema es nuestro (firma, secreto de integridad, formato).
            logger.critical(
                "[%s] Wompi rechazó por validación el cobro %s: %s",
                MISCONFIGURED_LOG_MARKER,
                reference,
                exc,
            )
            raise WompiIntegrationError(
                str(exc), status_code=exc.status_code, error_type=exc.error_type
            ) from exc
        raise


def get_transaction(transaction_id: str) -> dict:
    """Estado actual de una transacción (`GET /transactions/{id}`).

    Solo responde con la llave privada. Estados: PENDING, APPROVED, DECLINED,
    VOIDED y ERROR.

    Ref: https://docs.wompi.co/docs/colombia/transacciones/
    """
    return _request("GET", f"/transactions/{quote(str(transaction_id), safe='')}")


def void_payment_source(payment_source_id: int) -> dict:
    """Anula una fuente de pago (`PUT /payment_sources/{id}/void`).

    Queda en VOIDED y ya no se puede cobrar con ella.

    Ref: https://docs.wompi.co/docs/colombia/fuentes-de-pago/
    """
    return _request("PUT", f"/payment_sources/{int(payment_source_id)}/void")


# Ventana de tolerancia para el timestamp del webhook. Un evento firmado sigue
# siendo válido para siempre si no se mira la hora: quien capture uno de
# "APPROVED" puede reenviarlo indefinidamente para renovar la suscripción.
#
# El `timestamp` es la hora del evento, no la del envío. Wompi reintenta un
# evento que no recibió un 200 hasta 3 veces (a los 30 minutos, a las 3 horas y
# a las 24 horas) con ese mismo timestamp, así que esta ventana rechaza todos
# los reintentos: un evento solo entra en su primer envío. Lo que el webhook no
# entregue lo recoge la consulta periódica (`billing.tasks.poll_pending_payments`).
WEBHOOK_MAX_AGE_SECONDS = 300


def verify_webhook_signature(header_checksum: str, body_bytes: bytes) -> bool:
    """Valida el evento firmado de Wompi.

    Forma documentada del evento (el `timestamp` va en la RAÍZ; el objeto
    `signature` solo trae `properties` y `checksum`):

        {
          "event": "transaction.updated",
          "data": {"transaction": {"id": "...", "status": "APPROVED", ...}},
          "environment": "prod",
          "signature": {
            "properties": ["transaction.id", "transaction.status",
                           "transaction.amount_in_cents"],
            "checksum": "<sha256 hex>"
          },
          "timestamp": 1530291411,
          "sent_at": "2018-07-20T16:45:05.000Z"
        }

    El checksum es SHA256 de: los valores de cada ruta de `properties` resueltos
    DESDE `data` (no desde la raíz), concatenados en orden, más el `timestamp`
    del evento, más el secreto de eventos. El header X-Event-Checksum lleva ese
    mismo hash. `properties` cambia entre eventos: se lee siempre del evento.

    Antes el timestamp se leía solo de `signature.timestamp`, que la
    documentación no trae, y un evento con la forma documentada se rechazaba.
    Esa posición se acepta aún como respaldo cuando la raíz no lo trae.

    Ref: https://docs.wompi.co/docs/colombia/eventos/
    """
    if not settings.WOMPI_EVENTS_SECRET:
        logger.error("WOMPI_EVENTS_SECRET sin configurar: se rechaza el webhook")
        return False

    try:
        body = json.loads(body_bytes)
    except Exception:
        logger.exception("Wompi webhook: el cuerpo no es JSON")
        return False
    if not isinstance(body, dict):
        return False

    signature = body.get("signature")
    data = body.get("data")
    if not isinstance(signature, dict) or not isinstance(data, dict):
        return False

    properties = signature.get("properties")
    body_checksum = signature.get("checksum")
    timestamp = body.get("timestamp")
    if timestamp is None:
        timestamp = signature.get("timestamp")
    if not isinstance(properties, list) or not properties:
        return False
    if not body_checksum or timestamp is None:
        return False

    # Ventana anti-replay. Un evento "APPROVED" capturado renueva la
    # suscripción indefinidamente si nadie mira la hora. La documentación da el
    # timestamp en segundos (tiempo UNIX); por si llega en milisegundos se
    # normaliza a segundos solo para el chequeo de ventana, no para el hash.
    try:
        ts_seconds = int(timestamp)
    except TypeError, ValueError:
        return False
    if ts_seconds > 1_000_000_000_000:  # ~año 33658 en s ⇒ viene en ms
        ts_seconds //= 1000
    if abs(time.time() - ts_seconds) > WEBHOOK_MAX_AGE_SECONDS:
        logger.warning("Wompi webhook: timestamp fuera de ventana")
        return False

    # Cada property (p.ej. "transaction.id") se resuelve desde `data`.
    prop_values = ""
    for key in properties:
        val = data
        for segment in str(key).split("."):
            if isinstance(val, dict):
                val = val.get(segment, "")
            else:
                val = ""
                break
        prop_values += str(val)

    raw = f"{prop_values}{timestamp}{settings.WOMPI_EVENTS_SECRET}"
    expected = hashlib.sha256(raw.encode()).hexdigest()

    # El ejemplo de la documentación trae el hex en mayúsculas, así que se
    # compara sin distinguir caja. compare_digest evita filtrar por tiempo
    # cuántos caracteres acertó quien lo intente.
    provided = str(body_checksum).lower()
    if not hmac.compare_digest(expected.lower(), provided):
        return False

    # El header debe coincidir con el checksum del body cuando viene presente.
    if header_checksum and not hmac.compare_digest(provided, header_checksum.strip().lower()):
        return False

    return True
