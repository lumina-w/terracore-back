import hashlib
import json
import time

import pytest

from billing import wompi_service

SECRET = "test-events-secret"
# Rutas relativas a `data`, como las manda Wompi de verdad: el objeto signature
# del body las lista "transaction.id", no "data.transaction.id", y se resuelven
# desde `data`.
PROPERTIES = ["transaction.id", "transaction.status"]


@pytest.fixture(autouse=True)
def _secret(settings):
    settings.WOMPI_EVENTS_SECRET = SECRET


def _checksum(tx_id, status, timestamp):
    raw = f"{tx_id}{status}{timestamp}{SECRET}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _body(tx_id="tx-1", status="APPROVED", timestamp=None, checksum=None):
    """Evento firmado tal como llega de Wompi: la firma va en el body.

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
            "signature": {
                "properties": PROPERTIES,
                "checksum": checksum,
                "timestamp": timestamp,
            },
            "timestamp": timestamp,
        }
    ).encode()


def _header_of(body_bytes):
    """El X-Event-Checksum que Wompi manda: el mismo hash del body."""
    return json.loads(body_bytes)["signature"]["checksum"]


class TestValidSignature:
    def test_fresh_correct_signature_passes(self):
        body = _body()
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is True

    def test_passes_without_the_header_when_the_body_signature_is_valid(self):
        # El header es redundante con signature.checksum; si falta, basta el body.
        body = _body()
        assert wompi_service.verify_webhook_signature("", body) is True


class TestReplayProtection:
    def test_old_but_otherwise_valid_event_is_rejected(self):
        stale = int(time.time()) - wompi_service.WEBHOOK_MAX_AGE_SECONDS - 60
        body = _body(timestamp=stale)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False

    def test_event_just_inside_the_window_passes(self):
        recent = int(time.time()) - (wompi_service.WEBHOOK_MAX_AGE_SECONDS - 30)
        body = _body(timestamp=recent)
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is True

    def test_millisecond_timestamp_is_handled(self):
        # Wompi manda el timestamp en ms en algunos eventos.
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
                "signature": {
                    "properties": PROPERTIES,
                    "checksum": checksum,
                    "timestamp": timestamp,
                },
            }
        ).encode()
        assert wompi_service.verify_webhook_signature(checksum, tampered) is False

    def test_changing_the_transaction_id_is_rejected(self):
        timestamp = int(time.time())
        checksum = _checksum("tx-1", "APPROVED", timestamp)
        tampered = json.dumps(
            {
                "data": {"transaction": {"id": "otra-tx", "status": "APPROVED"}},
                "signature": {
                    "properties": PROPERTIES,
                    "checksum": checksum,
                    "timestamp": timestamp,
                },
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
        body = json.dumps({"data": {"transaction": {"id": "x", "status": "APPROVED"}}}).encode()
        assert wompi_service.verify_webhook_signature("", body) is False

    def test_missing_data_object_is_rejected(self):
        body = json.dumps(
            {"signature": {"properties": PROPERTIES, "checksum": "x", "timestamp": 1}}
        ).encode()
        assert wompi_service.verify_webhook_signature("", body) is False

    def test_non_json_body_is_rejected(self):
        assert wompi_service.verify_webhook_signature("", b"not json") is False

    def test_empty_properties_list_is_rejected(self):
        timestamp = int(time.time())
        body = json.dumps(
            {
                "data": {"transaction": {"id": "x", "status": "APPROVED"}},
                "signature": {"properties": [], "checksum": "x", "timestamp": timestamp},
            }
        ).encode()
        assert wompi_service.verify_webhook_signature("", body) is False


class TestFailsClosed:
    def test_unconfigured_secret_rejects_everything(self, settings):
        settings.WOMPI_EVENTS_SECRET = ""
        body = _body()
        assert wompi_service.verify_webhook_signature(_header_of(body), body) is False
