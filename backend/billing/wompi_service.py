import hashlib
import hmac
import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

PLAN_AMOUNTS_CENTS = {
    'semilla':     250_000_000,
    'profesional': 500_000_000,
    'enterprise':  1_000_000_000,
}


def get_plan_amount_cents(plan: str) -> int:
    return PLAN_AMOUNTS_CENTS[plan]


def _get_admin_email(tenant) -> str:
    from accounts.models import User
    user = (
        User.objects
        .filter(tenant=tenant, role=User.Role.ADMIN, is_active=True)
        .order_by('date_joined')
        .first()
    )
    return user.email if user else ''


def charge_card(tenant, payment_method, amount_in_cents: int, reference: str) -> dict:
    url = f'{settings.WOMPI_BASE_URL}/transactions'
    payload = {
        'amount_in_cents': amount_in_cents,
        'currency': 'COP',
        'payment_method': {
            'type': 'CARD',
            'token': payment_method.wompi_token,
            'installments': 1,
        },
        'reference': reference,
        'customer_email': _get_admin_email(tenant),
    }
    headers = {
        'Authorization': f'Bearer {settings.WOMPI_PRIVATE_KEY}',
        'Content-Type': 'application/json',
    }
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=30)
        resp.raise_for_status()
        return resp.json().get('data', {})
    except requests.HTTPError as exc:
        body = {}
        try:
            body = exc.response.json()
        except Exception:
            pass
        logger.exception('Wompi charge_card HTTP error: %s', body)
        raise RuntimeError(f'Wompi error {exc.response.status_code}: {body}') from exc
    except Exception as exc:
        logger.exception('Wompi charge_card unexpected error')
        raise RuntimeError(f'Wompi connection error: {exc}') from exc


# Ventana de tolerancia para el timestamp del webhook. Un evento firmado sigue
# siendo válido para siempre si no se mira la hora: quien capture uno de
# "APPROVED" puede reenviarlo indefinidamente para renovar la suscripción.
WEBHOOK_MAX_AGE_SECONDS = 300


def verify_webhook_signature(header_checksum: str, body_bytes: bytes) -> bool:
    """Valida el evento firmado de Wompi.

    Wompi manda la firma DENTRO del body, en un objeto `signature`:

        {
          "event": "transaction.updated",
          "data": {"transaction": {"id": "...", "status": "APPROVED", ...}},
          "signature": {
            "properties": ["transaction.id", "transaction.status"],
            "checksum": "<sha256 hex>",
            "timestamp": 1530291411
          },
          "timestamp": 1530291411
        }

    El checksum es SHA256 de: los valores de cada ruta de `properties` resueltos
    DESDE `data` (no desde la raíz), concatenados en orden, más el timestamp,
    más el secreto de eventos. El header X-Event-Checksum lleva ese mismo hash.

    Ref: https://docs.wompi.co/docs/en/eventos
    """
    if not settings.WOMPI_EVENTS_SECRET:
        logger.error('WOMPI_EVENTS_SECRET sin configurar: se rechaza el webhook')
        return False

    import json
    try:
        body = json.loads(body_bytes)
    except Exception:
        return False
    if not isinstance(body, dict):
        return False

    signature = body.get('signature')
    data = body.get('data')
    if not isinstance(signature, dict) or not isinstance(data, dict):
        return False

    properties = signature.get('properties')
    body_checksum = signature.get('checksum')
    timestamp = signature.get('timestamp')
    if not isinstance(properties, list) or not properties:
        return False
    if not body_checksum or timestamp is None:
        return False

    # Ventana anti-replay. Un evento "APPROVED" capturado renueva la
    # suscripción indefinidamente si nadie mira la hora. Wompi envía el
    # timestamp en segundos en unos eventos y en milisegundos en otros; se
    # normaliza a segundos solo para el chequeo de ventana, no para el hash.
    try:
        ts_seconds = int(timestamp)
    except (TypeError, ValueError):
        return False
    if ts_seconds > 1_000_000_000_000:  # ~año 33658 en s ⇒ viene en ms
        ts_seconds //= 1000
    if abs(time.time() - ts_seconds) > WEBHOOK_MAX_AGE_SECONDS:
        logger.warning('Wompi webhook: timestamp fuera de ventana')
        return False

    # Cada property (p.ej. "transaction.id") se resuelve desde `data`.
    prop_values = ''
    for key in properties:
        val = data
        for segment in str(key).split('.'):
            if isinstance(val, dict):
                val = val.get(segment, '')
            else:
                val = ''
                break
        prop_values += str(val)

    raw = f'{prop_values}{timestamp}{settings.WOMPI_EVENTS_SECRET}'
    expected = hashlib.sha256(raw.encode()).hexdigest()

    # Wompi ha usado mayúsculas y minúsculas en el hex según el evento, así que
    # se compara sin distinguir caja. compare_digest evita filtrar por tiempo
    # cuántos caracteres acertó quien lo intente.
    provided = str(body_checksum).lower()
    if not hmac.compare_digest(expected.lower(), provided):
        return False

    # El header debe coincidir con el checksum del body cuando viene presente.
    if header_checksum and not hmac.compare_digest(
        provided, header_checksum.strip().lower()
    ):
        return False

    return True
