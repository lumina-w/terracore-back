"""Notifications paths the main suites miss: the daily generation command, the
detail view enrichment for batches and rich snapshots, and the WhatsApp client's
handling of odd responses from Meta. No test reaches the network: `requests.post`
is replaced.
"""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
import requests
from django.core.management import call_command
from django.utils import timezone

from animals.models import Animal
from health.models import VaccineRecord
from notifications import whatsapp
from notifications.models import Notification
from production.models import ProductionBatch

pytestmark = pytest.mark.django_db


def _animal(tenant):
    return Animal.objects.create(
        tenant=tenant,
        code="N-1",
        name="Canela",
        type="bovino",
        breed="Gyr",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("300"),
        location="potrero",
        purchase_price=Decimal("0"),
    )


class TestGenerateNotificationsCommand:
    def test_overdue_dose_notifies_admins_once_and_old_entries_are_purged(self, users):
        admin, _, _ = users
        tenant = admin.tenant
        dosis = VaccineRecord.objects.create(
            tenant=tenant,
            animal=_animal(tenant),
            vaccine_name="Aftosa",
            applied_at=timezone.now() - timedelta(days=60),
            expires_at=timezone.localdate() - timedelta(days=3),
            result="exitoso",
        )
        old = Notification.objects.create(
            tenant=tenant, recipient=admin, type=Notification.Type.ANIMAL_CREATED, message="viejo"
        )
        Notification.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=91)
        )

        out = StringIO()
        call_command("generate_notifications", stdout=out)
        call_command("generate_notifications", stdout=StringIO())

        assert "Notificaciones generadas correctamente." in out.getvalue()
        overdue = Notification.objects.filter(
            type=Notification.Type.VACUNA_VENCIDA, referencia_id=dosis.id
        )
        assert overdue.filter(recipient=admin).count() == 1
        assert "Aftosa" in overdue.first().message
        assert not Notification.objects.filter(pk=old.pk).exists()


class TestDetailEnrichment:
    def test_batch_notification_carries_the_live_batch(self, users, auth_client):
        admin, _, _ = users
        tenant = admin.tenant
        batch = ProductionBatch.objects.create(
            tenant=tenant,
            batch_code="L-77",
            date=date(2025, 3, 1),
            product_type="leche",
            quantity=Decimal("12.5"),
            unit="litros",
            cost=Decimal("1000"),
            sale_price=None,
        )
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="lote",
            metadata={"model": "batch", "id": str(batch.id)},
        )
        response = auth_client(admin).get(f"/api/v1/notifications/{n.id}/")
        assert response.status_code == 200
        meta = response.data["metadata"]
        assert meta["codigo_lote"] == "L-77"
        assert meta["cantidad"] == "12.500"
        assert meta["costo"] == "1000.00"
        assert meta["precio_venta"] is None

    def test_rich_snapshot_is_returned_as_is(self, users, auth_client):
        admin, _, _ = users
        snapshot = {"model": "animal", "id": "x", "a": 1, "b": 2, "c": 3, "d": 4}
        n = Notification.objects.create(
            tenant=admin.tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="snap",
            metadata=snapshot,
        )
        response = auth_client(admin).get(f"/api/v1/notifications/{n.id}/")
        assert response.status_code == 200
        assert response.data["metadata"] == snapshot

    def test_someone_elses_notification_is_404(self, users, auth_client):
        admin, operator, _ = users
        n = Notification.objects.create(
            tenant=admin.tenant,
            recipient=operator,
            type=Notification.Type.ANIMAL_CREATED,
            message="ajena",
        )
        client = auth_client(admin)
        assert client.get(f"/api/v1/notifications/{n.id}/").status_code == 404
        assert client.delete(f"/api/v1/notifications/{n.id}/").status_code == 404
        assert Notification.objects.filter(pk=n.pk).exists()


class _FakeResponse:
    def __init__(self, status_code, body=None, json_error=False):
        self.status_code = status_code
        self._body = body
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._body


@pytest.fixture
def whatsapp_on(settings):
    settings.WHATSAPP_ENABLED = True
    settings.WHATSAPP_ACCESS_TOKEN = "token-de-prueba"
    settings.WHATSAPP_PHONE_NUMBER_ID = "12345"
    settings.WHATSAPP_API_VERSION = "v21.0"
    settings.WHATSAPP_TEMPLATE_LANGUAGE = "es"


class TestWhatsAppClient:
    def test_mask_phone_of_an_unparseable_number_is_empty(self):
        assert whatsapp.mask_phone("3001234567") == ""
        assert whatsapp.mask_phone(None) == ""

    def test_clean_param_collapses_whitespace_and_truncates(self):
        assert whatsapp.clean_param("a\n\tb    c") == "a b c"
        assert whatsapp.clean_param("") == "-"
        long = whatsapp.clean_param("x" * 500)
        assert len(long) == 400 and long.endswith("…")

    def test_not_configured_fails_closed(self, settings):
        settings.WHATSAPP_ENABLED = False
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "t", [])
        assert exc.value.retryable is False

    def test_success_returns_the_message_id(self, whatsapp_on, monkeypatch):
        sent = {}

        def fake_post(url, json, headers, timeout):
            sent.update(url=url, json=json, headers=headers)
            return _FakeResponse(200, {"messages": [{"id": "wamid.1"}]})

        monkeypatch.setattr(requests, "post", fake_post)
        assert whatsapp.send_template("+573001234567", "alerta", ["Hola"]) == "wamid.1"
        assert sent["url"].endswith("/v21.0/12345/messages")
        assert sent["json"]["to"] == "573001234567"
        assert sent["json"]["template"]["language"]["code"] == "es"

    def test_error_without_json_body_still_classifies_the_status(self, whatsapp_on, monkeypatch):
        monkeypatch.setattr(requests, "post", lambda *a, **k: _FakeResponse(503, json_error=True))
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "alerta", [])
        assert exc.value.retryable is True
        assert exc.value.status_code == 503
        assert "código Meta None" in str(exc.value)

    def test_client_error_is_not_retryable(self, whatsapp_on, monkeypatch):
        monkeypatch.setattr(
            requests, "post", lambda *a, **k: _FakeResponse(400, {"error": {"code": 132001}})
        )
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "alerta", [])
        assert exc.value.retryable is False
        assert "132001" in str(exc.value)

    @pytest.mark.parametrize(
        "response",
        [
            _FakeResponse(200, {"messages": []}),
            _FakeResponse(200, {}),
            _FakeResponse(200, json_error=True),
        ],
    )
    def test_unexpected_success_body_is_not_retryable(self, whatsapp_on, monkeypatch, response):
        monkeypatch.setattr(requests, "post", lambda *a, **k: response)
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "alerta", [])
        assert exc.value.retryable is False
        assert str(exc.value) == "Respuesta inesperada de WhatsApp."

    def test_network_error_hides_the_url(self, whatsapp_on, monkeypatch):
        def boom(*a, **k):
            raise requests.ConnectionError("https://graph.facebook.com/secret-path")

        monkeypatch.setattr(requests, "post", boom)
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "alerta", [])
        assert exc.value.retryable is True
        assert "secret-path" not in str(exc.value)
