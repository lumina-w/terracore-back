import hashlib
import json
import time

import pytest
from billing import wompi_service

SECRET = "test-events-secret"
# verify_webhook_signature resuelve las rutas de `properties` contra la RAIZ
# del body, no contra `data`. Wompi documenta sus properties como
# "transaction.id", que contra la raiz resuelve a cadena vacia y dejaria el
# checksum sin depender del body. Estos tests usan las rutas que la
# implementacion actual si resuelve; el desajuste con el formato real de Wompi
# esta reportado aparte.
PROPERTIES = "data.transaction.id+data.transaction.status"


@pytest.fixture(autouse=True)
def _secret(settings):
    settings.WOMPI_EVENTS_SECRET = SECRET


def _body(tx_id="tx-1", status="APPROVED"):
    return json.dumps(
        {"data": {"transaction": {"id": tx_id, "status": status}}}
    ).encode()


def _header(body_bytes, timestamp=None, checksum=None):
    timestamp = str(int(time.time())) if timestamp is None else str(timestamp)
    if checksum is None:
        body = json.loads(body_bytes)
        tx = body["data"]["transaction"]
        raw = f'{tx["id"]}{tx["status"]}{timestamp}{SECRET}'
        checksum = hashlib.sha256(raw.encode()).hexdigest()
    return f"checksum={checksum},timestamp={timestamp},properties={PROPERTIES}"


class TestValidSignature:
    def test_fresh_correct_signature_passes(self):
        body = _body()
        assert wompi_service.verify_webhook_signature(_header(body), body) is True


class TestReplayProtection:
    def test_old_but_otherwise_valid_event_is_rejected(self):
        body = _body()
        stale = int(time.time()) - wompi_service.WEBHOOK_MAX_AGE_SECONDS - 60
        assert wompi_service.verify_webhook_signature(
            _header(body, timestamp=stale), body
        ) is False

    def test_event_just_inside_the_window_passes(self):
        body = _body()
        recent = int(time.time()) - (wompi_service.WEBHOOK_MAX_AGE_SECONDS - 30)
        assert wompi_service.verify_webhook_signature(
            _header(body, timestamp=recent), body
        ) is True

    def test_non_numeric_timestamp_is_rejected(self):
        body = _body()
        header = f"checksum=deadbeef,timestamp=ayer,properties={PROPERTIES}"
        assert wompi_service.verify_webhook_signature(header, body) is False


class TestTamperedPayload:
    def test_body_must_affect_the_checksum(self):
        """Si las properties no resuelven, el checksum ignora el body y
        cualquier payload pasa con una firma capturada."""
        body = _body()
        header = _header(body)
        assert wompi_service.verify_webhook_signature(header, body) is True
        assert wompi_service.verify_webhook_signature(
            header, _body(tx_id="otra-tx")
        ) is False

    def test_checksum_of_another_body_is_rejected(self):
        signed = _body(status="DECLINED")
        header = _header(signed)
        tampered = _body(status="APPROVED")
        assert wompi_service.verify_webhook_signature(header, tampered) is False

    def test_wrong_checksum_is_rejected(self):
        body = _body()
        assert wompi_service.verify_webhook_signature(
            _header(body, checksum="0" * 64), body
        ) is False

    def test_missing_fields_are_rejected(self):
        body = _body()
        assert wompi_service.verify_webhook_signature("", body) is False
        assert wompi_service.verify_webhook_signature(
            f"timestamp={int(time.time())}", body
        ) is False


class TestFailsClosed:
    def test_unconfigured_secret_rejects_everything(self, settings):
        settings.WOMPI_EVENTS_SECRET = ""
        body = _body()
        assert wompi_service.verify_webhook_signature(_header(body), body) is False
