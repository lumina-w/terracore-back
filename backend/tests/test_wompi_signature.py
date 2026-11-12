"""Firma de los eventos (webhook) de Wompi.

La forma del evento es la que documenta Wompi
(https://docs.wompi.co/docs/colombia/eventos/, leída el 2026-11-12): el
`timestamp` va en la RAÍZ del evento y el objeto `signature` solo trae
`properties` y `checksum`. Antes estos tests ponían el timestamp también dentro
de `signature`, que era donde lo leía el código: así un evento con la forma
documentada se rechazaba y ningún test lo veía.

Ningún test habla con Wompi: el evento se arma y se firma aquí.
"""

import hashlib
import json
import time
from unittest.mock import patch

import pytest

from billing import wompi_service

SECRET = "test-events-secret"
# Rutas relativas a `data`, como las manda Wompi: el objeto signature las lista
# "transaction.id", no "data.transaction.id", y se resuelven desde `data`.
PROPERTIES = ["transaction.id", "transaction.status"]


@pytest.fixture(autouse=True)
def _secret(settings):
    settings.WOMPI_EVENTS_SECRET = SECRET


def _checksum(tx_id, status, timestamp):
    raw = f"{tx_id}{status}{timestamp}{SECRET}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _body(tx_id="tx-1", status="APPROVED", timestamp=None, checksum=None):
    """Evento firmado con la forma documentada: timestamp en la raíz.

    El checksum se puede forzar para simular manipulación; por defecto se
    calcula bien.
    """
    timestamp = int(time.time()) if timestamp is None else timestamp
    if checksum is None:
        checksum = _checksum(tx_id, status, timestamp)
    return json.dumps(
        {
            "event": "transaction.updated",
            "data": {"transaction": {"id": tx_id, "status": status}},
            "environment": "test",
            "signature": {"properties": PROPERTIES, "checksum": checksum},
            "timestamp": timestamp,
            "sent_at": "2026-11-12T05:00:00.000Z",
        }
    ).encode()


def _header_of(body_bytes):
    """El X-Event-Checksum que Wompi manda: el mismo hash del body."""
    return json.loads(body_bytes)["signature"]["checksum"]


# ── El ejemplo de la documentación ───────────────────────────────────────────
#
# Evento, secreto y cadena concatenada copiados de la página "Eventos".
DOC_SECRET = "prod_events_OcHnIzeBl5socpwByQ4hA52Em3USQ93Z"
DOC_TIMESTAMP = 1530291411
DOC_EVENT = {
    "event": "transaction.updated",
    "data": {
        "transaction": {
            "id": "1234-1610641025-49201",
            "amount_in_cents": 4490000,
            "reference": "MZQ3X2DE2SMX",
            "customer_email": "juan.perez@gmail.com",
            "currency": "COP",
            "payment_method_type": "NEQUI",
            "redirect_url": "https://mitienda.com.co/pagos/redireccion",
            "status": "APPROVED",
            "shipping_address": None,
            "payment_link_id": None,
            "payment_source_id": None,
        }
    },
    "environment": "prod",
    "signature": {
        "properties": [
            "transaction.id",
            "transaction.status",
            "transaction.amount_in_cents",
        ],
        "checksum": "3476DDA50F64CD7CBD160689640506FEBEA93239BC524FC0469B2C68A3CC8BD0",
    },
    "timestamp": DOC_TIMESTAMP,
    "sent_at": "2018-07-20T16:45:05.000Z",
}
# "El resultado final de la concatenación debería ser", paso 3 de la página:
# propiedades en orden, timestamp del evento y secreto, sin separadores.
DOC_CONCATENATED = (
    "1234-1610641025-49201APPROVED44900001530291411prod_events_OcHnIzeBl5socpwByQ4hA52Em3USQ93Z"
)
# El checksum que la página imprime en el paso 4 y en el evento de ejemplo.
DOC_PRINTED_CHECKSUM = DOC_EVENT["signature"]["checksum"]


@pytest.fixture
def at_the_documented_event(settings):
    """Secreto del ejemplo y reloj en el instante del evento de ejemplo, para
    que la ventana anti-replay no lo rechace por ser de 2018."""
    settings.WOMPI_EVENTS_SECRET = DOC_SECRET
    with patch("billing.wompi_service.time.time", return_value=DOC_TIMESTAMP + 2):
        yield


def _documented_event(checksum):
    event = json.loads(json.dumps(DOC_EVENT))
    event["signature"]["checksum"] = checksum
    return json.dumps(event).encode()


@pytest.mark.usefixtures("at_the_documented_event")
class TestDocumentedExampleEvent:
    """El evento de ejemplo de la página, tal cual: propiedades, timestamp en la
    raíz, sin timestamp dentro de `signature`, y el secreto del ejemplo."""

    def test_it_verifies_with_the_sha256_of_the_documented_concatenation(self):
        """El checksum es SHA256 de la cadena que la página arma paso a paso.

        Si el código leyera el timestamp de otro sitio, cambiara el orden o no
        resolviera las propiedades desde `data`, este hash no coincidiría.
        """
        checksum = hashlib.sha256(DOC_CONCATENATED.encode()).hexdigest()
        body = _documented_event(checksum)

        assert wompi_service.verify_webhook_signature(checksum, body) is True

    def test_it_verifies_in_uppercase_like_the_page_prints_it(self):
        checksum = hashlib.sha256(DOC_CONCATENATED.encode()).hexdigest().upper()
        body = _documented_event(checksum)

        assert wompi_service.verify_webhook_signature(checksum, body) is True

    def test_the_checksum_printed_on_the_page_is_not_the_hash_of_its_own_example(self):
        """Hallazgo de la documentación, para que nadie "arregle" la fórmula.

        La página imprime `3476DDA5...` como resultado ("se obtiene por ejemplo
        el siguiente resultado"), pero el SHA256 de la cadena que ella misma
        arma con su secreto de ejemplo es otro. El valor impreso es ilustrativo:
        con la fórmula documentada ese evento literal no verifica. Queda en la
        lista de cosas por confirmar con un evento real del sandbox.
        """
        real = hashlib.sha256(DOC_CONCATENATED.encode()).hexdigest().upper()
        assert real != DOC_PRINTED_CHECKSUM

        body = json.dumps(DOC_EVENT).encode()
        assert wompi_service.verify_webhook_signature(DOC_PRINTED_CHECKSUM, body) is False

    def test_a_different_amount_breaks_it(self):
        """`transaction.amount_in_cents` es una de las propiedades firmadas."""
        checksum = hashlib.sha256(DOC_CONCATENATED.encode()).hexdigest()
        event = json.loads(_documented_event(checksum))
        event["data"]["transaction"]["amount_in_cents"] = 1

        assert wompi_service.verify_webhook_signature(checksum, json.dumps(event).encode()) is False

    def test_a_different_root_timestamp_breaks_it(self):
        """El timestamp de la raíz entra en el hash: cambiarlo invalida la firma."""
        checksum = hashlib.sha256(DOC_CONCATENATED.encode()).hexdigest()
        event = json.loads(_documented_event(checksum))
        event["timestamp"] = DOC_TIMESTAMP + 1

        assert wompi_service.verify_webhook_signature(checksum, json.dumps(event).encode()) is False


class TestValidSignature:
    def test_fresh_correct_signature_passes(self):
        body = _body()
        assert "timestamp" not in json.loads(body)["signature"]
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is True

    def test_passes_without_the_header_when_the_body_signature_is_valid(self):
        # El header es redundante con signature.checksum; si falta, basta el body.
        body = _body()
        assert wompi_service.verify_webhook_signature("", body) is True

    def test_the_properties_are_read_from_the_event_not_assumed(self):
        """ "Los properties pueden variar": se firma con las que traiga el evento."""
        timestamp = int(time.time())
        properties = ["transaction.status", "transaction.reference", "transaction.id"]
        checksum = hashlib.sha256(f"APPROVEDREF-1tx-1{timestamp}{SECRET}".encode()).hexdigest()
        body = json.dumps(
            {
                "event": "transaction.updated",
                "data": {"transaction": {"id": "tx-1", "status": "APPROVED", "reference": "REF-1"}},
                "signature": {"properties": properties, "checksum": checksum},
                "timestamp": timestamp,
            }
        ).encode()

        assert wompi_service.verify_webhook_signature(checksum, body) is True


class TestTimestampPosition:
    def test_the_root_timestamp_wins_over_one_inside_the_signature(self):
        """El documentado es el de la raíz: con los dos presentes, firma ese."""
        timestamp = int(time.time())
        checksum = _checksum("tx-1", "APPROVED", timestamp)
        body = json.dumps(
            {
                "data": {"transaction": {"id": "tx-1", "status": "APPROVED"}},
                "signature": {
                    "properties": PROPERTIES,
                    "checksum": checksum,
                    "timestamp": timestamp - 9999,
                },
                "timestamp": timestamp,
            }
        ).encode()

        assert wompi_service.verify_webhook_signature(checksum, body) is True

    def test_the_old_in_signature_position_is_still_accepted_as_a_fallback(self):
        """Solo cuando la raíz no lo trae. No es la forma documentada."""
        timestamp = int(time.time())
        checksum = _checksum("tx-1", "APPROVED", timestamp)
        body = json.dumps(
            {
                "data": {"transaction": {"id": "tx-1", "status": "APPROVED"}},
                "signature": {
                    "properties": PROPERTIES,
                    "checksum": checksum,
                    "timestamp": timestamp,
                },
            }
        ).encode()

        assert wompi_service.verify_webhook_signature(checksum, body) is True

    def test_no_timestamp_anywhere_is_rejected(self):
        checksum = _checksum("tx-1", "APPROVED", "")
        body = json.dumps(
            {
                "data": {"transaction": {"id": "tx-1", "status": "APPROVED"}},
                "signature": {"properties": PROPERTIES, "checksum": checksum},
            }
        ).encode()

        assert wompi_service.verify_webhook_signature(checksum, body) is False


class TestReplayProtection:
    def test_old_but_otherwise_valid_event_is_rejected(self):
        stale = int(time.time()) - wompi_service.WEBHOOK_MAX_AGE_SECONDS - 60
        body = _body(timestamp=stale)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False

    @pytest.mark.parametrize("retry_after_seconds", [30 * 60, 3 * 60 * 60, 24 * 60 * 60])
    def test_every_retry_of_wompi_falls_outside_the_window(self, retry_after_seconds):
        """Wompi reintenta un evento sin respuesta 200 a los 30 minutos, a las 3
        horas y a las 24 horas, y el `timestamp` es el del evento, no el del
        envío. Con la ventana de 300 segundos ningún reintento entra: lo que el
        primer envío no entregó lo recoge la consulta periódica
        (`billing.tasks.poll_pending_payments`)."""
        assert retry_after_seconds > wompi_service.WEBHOOK_MAX_AGE_SECONDS
        body = _body(timestamp=int(time.time()) - retry_after_seconds)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False

    def test_event_just_inside_the_window_passes(self):
        recent = int(time.time()) - (wompi_service.WEBHOOK_MAX_AGE_SECONDS - 30)
        body = _body(timestamp=recent)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is True

    def test_the_window_is_still_300_seconds(self):
        """La ventana no se tocó con este cambio: relajarla es decisión del dueño."""
        assert wompi_service.WEBHOOK_MAX_AGE_SECONDS == 300

    def test_millisecond_timestamp_is_handled(self):
        # La documentación lo da en segundos; por si llega en milisegundos.
        recent_ms = int(time.time()) * 1000
        body = _body(timestamp=recent_ms)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is True

    def test_non_numeric_timestamp_is_rejected(self):
        body = _body(timestamp="ayer")
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False


class TestTamperedPayload:
    def test_changing_the_status_after_signing_is_rejected(self):
        """El ataque que la firma existe para frenar: firmar DECLINED y enviar
        APPROVED."""
        timestamp = int(time.time())
        checksum = _checksum("tx-1", "DECLINED", timestamp)
        tampered = json.dumps(
            {
                "event": "transaction.updated",
                "data": {"transaction": {"id": "tx-1", "status": "APPROVED"}},
                "signature": {"properties": PROPERTIES, "checksum": checksum},
                "timestamp": timestamp,
            }
        ).encode()
        assert wompi_service.verify_webhook_signature(checksum, tampered) is False

    def test_changing_the_transaction_id_is_rejected(self):
        timestamp = int(time.time())
        checksum = _checksum("tx-1", "APPROVED", timestamp)
        tampered = json.dumps(
            {
                "data": {"transaction": {"id": "otra-tx", "status": "APPROVED"}},
                "signature": {"properties": PROPERTIES, "checksum": checksum},
                "timestamp": timestamp,
            }
        ).encode()
        assert wompi_service.verify_webhook_signature(checksum, tampered) is False

    def test_wrong_checksum_is_rejected(self):
        body = _body(checksum="0" * 64)
        assert wompi_service.verify_webhook_signature("0" * 64, body) is False

    def test_header_that_contradicts_the_body_is_rejected(self):
        # Firma correcta en el body, pero el header trae otro hash.
        body = _body()
        assert wompi_service.verify_webhook_signature("deadbeef", body) is False


class TestMalformedInput:
    def test_missing_signature_object_is_rejected(self):
        body = json.dumps(
            {"data": {"transaction": {"id": "x", "status": "APPROVED"}}, "timestamp": 1}
        ).encode()
        assert wompi_service.verify_webhook_signature("", body) is False

    def test_missing_data_object_is_rejected(self):
        body = json.dumps(
            {"signature": {"properties": PROPERTIES, "checksum": "x"}, "timestamp": 1}
        ).encode()
        assert wompi_service.verify_webhook_signature("", body) is False

    def test_non_json_body_is_rejected(self):
        assert wompi_service.verify_webhook_signature("", b"not json") is False

    def test_a_json_body_that_is_not_an_object_is_rejected(self):
        assert wompi_service.verify_webhook_signature("", b"[1, 2, 3]") is False

    def test_empty_properties_list_is_rejected(self):
        timestamp = int(time.time())
        body = json.dumps(
            {
                "data": {"transaction": {"id": "x", "status": "APPROVED"}},
                "signature": {"properties": [], "checksum": "x"},
                "timestamp": timestamp,
            }
        ).encode()
        assert wompi_service.verify_webhook_signature("", body) is False


class TestFailsClosed:
    def test_unconfigured_secret_rejects_everything(self, settings):
        settings.WOMPI_EVENTS_SECRET = ""
        body = _body()
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False
