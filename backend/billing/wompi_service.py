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


def verify_webhook_signature(signature_header: str, body_bytes: bytes) -> bool:
    """
    Wompi sends X-Event-Checksum: SHA256(properties + timestamp + events_secret).
    The signature_header format is: "checksum=<hex>,timestamp=<ts>,properties=<props>".
    """
    if not settings.WOMPI_EVENTS_SECRET:
        logger.error('WOMPI_EVENTS_SECRET sin configurar: se rechaza el webhook')
        return False

    try:
        parts = dict(p.split('=', 1) for p in signature_header.split(',') if '=' in p)
        checksum = parts.get('checksum', '')
        timestamp = parts.get('timestamp', '')
        properties = parts.get('properties', '')
    except Exception:
        return False

    if not checksum or not timestamp or not properties:
        return False

    try:
        age = time.time() - int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(age) > WEBHOOK_MAX_AGE_SECONDS:
        logger.warning('Wompi webhook: timestamp fuera de ventana (%.0fs)', age)
        return False

    # Reconstruct the signed payload: each property value from JSON body + timestamp + secret
    import json
    try:
        body = json.loads(body_bytes)
    except Exception:
        return False

    prop_values = ''
    for key in properties.split('+'):
        val = body
        for segment in key.split('.'):
            if isinstance(val, dict):
                val = val.get(segment, '')
            else:
                val = ''
        prop_values += str(val)

    raw = f'{prop_values}{timestamp}{settings.WOMPI_EVENTS_SECRET}'
    expected = hashlib.sha256(raw.encode()).hexdigest()
    # compare_digest en vez de == para no filtrar por tiempo cuántos caracteres
    # del checksum acertó quien lo esté probando.
    return hmac.compare_digest(expected, checksum)
