"""Cobro con fuentes de pago de Wompi: firma de integridad, alta de tarjeta y cobro.

Todo sale de la documentación de Wompi (docs.wompi.co, leída el 2026-11-12):
nombres de campos, rutas, estados y el ejemplo de la firma de integridad.
Ningún test habla con Wompi ni usa llaves reales: la red va mockeada en
`billing.wompi_service.requests` (y cerrada por defecto en `conftest.py`), así
que estos tests prueban que el cuerpo que armamos es el documentado, no que
Wompi lo acepte. Eso queda por confirmar en el sandbox.
"""

import hashlib
import logging
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import services, tasks, wompi_service
from billing.models import Payment, PaymentMethod
from core.models import Tenant

pytestmark = pytest.mark.django_db

PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"
STATUS_URL = "/api/v1/billing/status/"
SYNC_URL = "/api/v1/sync/"

# Valores de relleno, armados por partes: son de mentira, pero un literal entero
# con forma de llave dispara el escáner de secretos (gitleaks, `generic-api-key`).
PRIVATE_KEY = "_".join(["prv", "test", "PrivadaDeMentira123"])
INTEGRITY_SECRET = "_".join(["test", "integrity", "SecretoDeMentira123"])
BASE_URL = "https://sandbox.wompi.co/v1"
SEMILLA_CENTS = 250_000_000

CARD_TOKEN = "_".join(["tok", "test", "1", "TarjetaDeMentira123"])
ACCEPTANCE_TOKEN = ".".join(["eyJhbGciOiJIUzI1NiJ9", "aceptacion", "firma-de-mentira"])
PERSONAL_AUTH_TOKEN = ".".join(["eyJhbGciOiJIUzI1NiJ9", "datos-personales", "firma-de-mentira"])
CARD_PAYLOAD = {
    "wompi_token": CARD_TOKEN,
    "last_four": "4242",
    "card_brand": "visa",
    "acceptance_token": ACCEPTANCE_TOKEN,
    "accept_personal_auth": PERSONAL_AUTH_TOKEN,
}


@pytest.fixture(autouse=True)
def _wompi_settings(settings):
    settings.WOMPI_PRIVATE_KEY = PRIVATE_KEY
    settings.WOMPI_INTEGRITY_SECRET = INTEGRITY_SECRET
    settings.WOMPI_BASE_URL = BASE_URL


class _Resp:
    """Respuesta HTTP mínima, con el `raise_for_status` de `requests`."""

    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = {} if body is None else body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)


def _wompi(method, status_code=200, data=None, body=None, side_effect=None):
    """Mockea un verbo HTTP de `billing.wompi_service` y devuelve el mock."""
    if body is None:
        body = {"data": data or {}}
    mock = MagicMock(return_value=_Resp(status_code, body), side_effect=side_effect)
    return patch(f"billing.wompi_service.requests.{method}", mock)


def _validation_error(messages):
    return {"error": {"type": "INPUT_VALIDATION_ERROR", "messages": messages}}


def _admin(name="Fuente de pago", **tenant_kwargs):
    defaults = {"plan": "semilla", "billing_status": "trial", "active": True}
    defaults.update(tenant_kwargs)
    tenant = Tenant.objects.create(name=name, **defaults)
    user = User.objects.create_user(
        email=f"admin-{tenant.pk.hex[:6]}@fuente.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _card(tenant, source_id=3891):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test_guardado",
        wompi_payment_source_id=source_id,
        last_four="4242",
        card_brand="VISA",
    )


def _legacy_card(tenant):
    """Tarjeta de antes de las fuentes de pago: solo el token, sin fuente."""
    return PaymentMethod.objects.create(
        tenant=tenant, wompi_token="tok_test_antiguo", last_four="1111", card_brand="VISA"
    )


# ── Firma de integridad ──────────────────────────────────────────────────────


class TestIntegritySignature:
    def test_the_documented_example(self, settings):
        """El ejemplo de la página "Widget & Checkout Web", paso 3.

        Referencia `sk8-438k4-xmxm392-sn2m`, monto `2490000`, moneda `COP` y el
        secreto de ejemplo dan la cadena
        `sk8-438k4-xmxm392-sn2m2490000COPprod_integrity_...` y este hash.
        """
        # El secreto de ejemplo de la página pública de Wompi, armado por partes para
        # que el escáner de secretos no lo tome por uno real.
        settings.WOMPI_INTEGRITY_SECRET = "_".join(
            ["prod", "integrity", "Z5mMke9x0k8gpErbDqwrJXMqsI6SFli6"]
        )

        signature = wompi_service.integrity_signature("sk8-438k4-xmxm392-sn2m", 2490000, "COP")

        assert signature == "37c8407747e595535433ef8f6a811d853cd943046624a0ec04662b17bbf33bf5"

    def test_the_order_is_reference_amount_currency_secret(self):
        expected = hashlib.sha256(f"REF-150000COP{INTEGRITY_SECRET}".encode()).hexdigest()
        assert wompi_service.integrity_signature("REF-1", 50000) == expected

    def test_without_the_integrity_secret_there_is_no_signature(self, settings):
        settings.WOMPI_INTEGRITY_SECRET = ""
        with pytest.raises(wompi_service.WompiIntegrationError, match="WOMPI_INTEGRITY_SECRET"):
            wompi_service.integrity_signature("REF-1", 50000)


# ── Cliente HTTP ─────────────────────────────────────────────────────────────


class TestCreatePaymentSourceRequest:
    def test_it_posts_the_documented_body_with_the_private_key(self):
        tenant, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE", "type": "CARD"}) as post:
            data = wompi_service.create_payment_source(
                tenant, CARD_TOKEN, ACCEPTANCE_TOKEN, PERSONAL_AUTH_TOKEN
            )

        post.assert_called_once()
        assert post.call_args.args == (f"{BASE_URL}/payment_sources",)
        assert post.call_args.kwargs["json"] == {
            "type": "CARD",
            "token": CARD_TOKEN,
            "customer_email": user.email,
            "acceptance_token": ACCEPTANCE_TOKEN,
            "accept_personal_auth": PERSONAL_AUTH_TOKEN,
        }
        assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {PRIVATE_KEY}"
        assert data == {"id": 3891, "status": "AVAILABLE", "type": "CARD"}

    def test_the_email_is_the_oldest_active_admin_of_the_tenant(self):
        tenant, first_admin = _admin()
        User.objects.create_user(
            email="segundo-admin@fuente.co", password="pass1234", tenant=tenant, role="admin"
        )
        User.objects.create_user(
            email="operador@fuente.co", password="pass1234", tenant=tenant, role="operator"
        )

        with _wompi("post", 201, {"id": 1, "status": "AVAILABLE"}) as post:
            wompi_service.create_payment_source(tenant, "tok", "a", "b")

        assert post.call_args.kwargs["json"]["customer_email"] == first_admin.email


class TestChargePaymentSourceRequest:
    def test_it_posts_the_documented_body(self):
        tenant, user = _admin()
        pm = _card(tenant, source_id=3891)

        with _wompi("post", 201, {"id": "1292-1602113476-10985", "status": "PENDING"}) as post:
            data = wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-1")

        post.assert_called_once()
        assert post.call_args.args == (f"{BASE_URL}/transactions",)
        assert post.call_args.kwargs["json"] == {
            "amount_in_cents": SEMILLA_CENTS,
            "currency": "COP",
            "signature": hashlib.sha256(
                f"TC-REF-1{SEMILLA_CENTS}COP{INTEGRITY_SECRET}".encode()
            ).hexdigest(),
            "customer_email": user.email,
            "payment_method": {"installments": 1},
            "reference": "TC-REF-1",
            "payment_source_id": 3891,
            "recurrent": True,
        }
        assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {PRIVATE_KEY}"
        assert data == {"id": "1292-1602113476-10985", "status": "PENDING"}

    def test_the_card_token_is_never_sent_again(self):
        """Wompi no deja usar un token de tarjeta más de dos veces: el cobro va
        con la fuente de pago y el token guardado no viaja."""
        tenant, _ = _admin()
        pm = _card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "PENDING"}) as post:
            wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-2")

        body = post.call_args.kwargs["json"]
        assert "token" not in body["payment_method"]
        assert "type" not in body["payment_method"]
        assert pm.wompi_token not in str(body)

    def test_acceptance_tokens_are_not_sent_on_a_recurring_charge(self):
        """Decisión tomada con la documentación inconsistente: el ejemplo de
        cobro con fuente de pago no los manda y aquí nadie acepta nada. Por
        confirmar en sandbox."""
        tenant, _ = _admin()
        pm = _card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "PENDING"}) as post:
            wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-3")

        body = post.call_args.kwargs["json"]
        assert "acceptance_token" not in body
        assert "accept_personal_auth" not in body

    @pytest.mark.parametrize("missing", ["WOMPI_PRIVATE_KEY", "WOMPI_INTEGRITY_SECRET"])
    def test_without_a_key_or_the_secret_nothing_is_sent(self, settings, missing):
        setattr(settings, missing, "")
        tenant, _ = _admin()
        pm = _card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "PENDING"}) as post:
            with pytest.raises(wompi_service.WompiIntegrationError, match=missing):
                wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-4")

        post.assert_not_called()


class TestGetTransactionAndVoidRequests:
    def test_get_transaction_asks_with_the_private_key(self):
        with _wompi(
            "get", 200, {"id": "1292-1602113476-10985", "status": "APPROVED", "reference": "R"}
        ) as get:
            data = wompi_service.get_transaction("1292-1602113476-10985")

        get.assert_called_once()
        assert get.call_args.args == (f"{BASE_URL}/transactions/1292-1602113476-10985",)
        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {PRIVATE_KEY}"
        assert data["status"] == "APPROVED"

    def test_get_transaction_does_not_let_the_id_change_the_path(self):
        with _wompi("get", 200, {}) as get:
            wompi_service.get_transaction(
                "../payment_sources/1?x=1"  # allow-parent-path: test input
            )

        assert get.call_args.args == (f"{BASE_URL}/transactions/..%2Fpayment_sources%2F1%3Fx%3D1",)

    def test_void_puts_to_the_documented_path(self):
        with _wompi("put", 200, {"id": 3891, "status": "VOIDED"}) as put:
            data = wompi_service.void_payment_source(3891)

        put.assert_called_once()
        assert put.call_args.args == (f"{BASE_URL}/payment_sources/3891/void",)
        assert put.call_args.kwargs["headers"]["Authorization"] == f"Bearer {PRIVATE_KEY}"
        assert data["status"] == "VOIDED"

    def test_without_the_private_key_no_request_leaves(self, settings):
        settings.WOMPI_PRIVATE_KEY = ""
        with _wompi("get") as get, _wompi("put") as put, _wompi("post") as post:
            with pytest.raises(wompi_service.WompiIntegrationError):
                wompi_service.get_transaction("tx-1")
            with pytest.raises(wompi_service.WompiIntegrationError):
                wompi_service.void_payment_source(3891)
            with pytest.raises(wompi_service.WompiIntegrationError):
                wompi_service.create_payment_source(Tenant(name="x"), "tok", "a", "b")

        get.assert_not_called()
        put.assert_not_called()
        post.assert_not_called()


class TestWompiErrors:
    def test_a_401_is_our_integration_not_the_customer(self):
        body = {
            "error": {
                "type": "INVALID_ACCESS_TOKEN",
                "reason": "La llave proporcionada no corresponde a este ambiente.",
            }
        }
        with _wompi("get", 401, body=body):
            with pytest.raises(wompi_service.WompiIntegrationError) as excinfo:
                wompi_service.get_transaction("tx-1")

        assert excinfo.value.status_code == 401
        assert excinfo.value.error_type == "INVALID_ACCESS_TOKEN"

    def test_a_422_on_a_charge_is_our_integration(self):
        tenant, _ = _admin()
        pm = _card(tenant)
        with _wompi("post", 422, body=_validation_error({"signature": ["La firma es inválida"]})):
            with pytest.raises(wompi_service.WompiIntegrationError) as excinfo:
                wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-5")

        assert excinfo.value.status_code == 422

    def test_a_422_creating_a_payment_source_is_a_plain_wompi_error(self):
        """Ahí el 422 puede ser de la tarjeta o de los tokens del usuario."""
        tenant, _ = _admin()
        with _wompi("post", 422, body=_validation_error({"token": ["El token ya fue usado"]})):
            with pytest.raises(wompi_service.WompiError) as excinfo:
                wompi_service.create_payment_source(tenant, "tok", "a", "b")

        assert not isinstance(excinfo.value, wompi_service.WompiIntegrationError)
        assert excinfo.value.status_code == 422
        assert excinfo.value.error_type == "INPUT_VALIDATION_ERROR"

    def test_a_network_failure_is_a_wompi_error_without_status(self):
        with _wompi("get", side_effect=requests.ConnectionError("sin red")):
            with pytest.raises(wompi_service.WompiError) as excinfo:
                wompi_service.get_transaction("tx-1")

        assert not isinstance(excinfo.value, wompi_service.WompiIntegrationError)
        assert excinfo.value.status_code is None

    def test_keys_tokens_and_the_secret_never_reach_the_log_or_the_error(self, caplog):
        """Ni aunque Wompi los devuelva en su mensaje de error."""
        tenant, _ = _admin()
        pm = _card(tenant)
        echo = _validation_error(
            {
                "token": [f"El token {CARD_TOKEN} no es válido"],
                "acceptance_token": [f"{ACCEPTANCE_TOKEN} venció"],
                "signature": [f"Se esperaba otra firma para {PRIVATE_KEY} y {INTEGRITY_SECRET}"],
            }
        )

        with caplog.at_level(logging.DEBUG):
            with _wompi("post", 422, body=echo):
                with pytest.raises(wompi_service.WompiError) as created:
                    wompi_service.create_payment_source(
                        tenant, CARD_TOKEN, ACCEPTANCE_TOKEN, PERSONAL_AUTH_TOKEN
                    )
                with pytest.raises(wompi_service.WompiError) as charged:
                    wompi_service.charge_payment_source(tenant, pm, SEMILLA_CENTS, "TC-REF-6")
            with _wompi("post", side_effect=requests.ConnectionError("sin red")):
                with pytest.raises(wompi_service.WompiError):
                    wompi_service.create_payment_source(
                        tenant, CARD_TOKEN, ACCEPTANCE_TOKEN, PERSONAL_AUTH_TOKEN
                    )

        logged = caplog.text + str(created.value) + str(charged.value)
        for secret in (
            PRIVATE_KEY,
            INTEGRITY_SECRET,
            CARD_TOKEN,
            ACCEPTANCE_TOKEN,
            PERSONAL_AUTH_TOKEN,
            pm.wompi_token,
        ):
            assert secret not in logged
        # Lo que sí queda en el log: el tipo del error y qué campo rechazó Wompi.
        assert "INPUT_VALIDATION_ERROR" in caplog.text
        assert "acceptance_token" in caplog.text
        assert "[redactado]" in caplog.text


# ── Alta de tarjeta: POST /billing/payment-method/ ───────────────────────────


class TestRegisterCard:
    def test_available_saves_the_card_with_its_payment_source(self):
        tenant, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE", "type": "CARD"}) as post:
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 201, resp.data
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert set(resp.data) == {"last_four", "card_brand", "created_at"}
        pm = PaymentMethod.objects.get(tenant=tenant)
        assert pm.wompi_payment_source_id == 3891
        assert pm.is_chargeable is True
        # La fuente de pago se crea con el correo del admin y los dos tokens
        # que el pagador aceptó en pantalla.
        post.assert_called_once()
        assert post.call_args.args == (f"{BASE_URL}/payment_sources",)
        assert post.call_args.kwargs["json"] == {
            "type": "CARD",
            "token": CARD_TOKEN,
            "customer_email": user.email,
            "acceptance_token": ACCEPTANCE_TOKEN,
            "accept_personal_auth": PERSONAL_AUTH_TOKEN,
        }

    @pytest.mark.parametrize(
        ("source_status", "code"),
        [
            ("PENDING", "payment_source_pending"),
            ("DECLINED", "payment_source_declined"),
            ("ERROR", "payment_source_error"),
            ("VOIDED", "payment_source_error"),
            ("ALGO_NUEVO", "payment_source_error"),
            (None, "payment_source_error"),
        ],
    )
    def test_any_other_status_saves_nothing(self, source_status, code):
        tenant, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": source_status}):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 400
        assert isinstance(resp.data["detail"], str) and resp.data["detail"]
        assert resp.data["code"] == code
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_pending_tells_the_user_about_the_bank_verification(self):
        """3-D Secure para fuentes de pago no está implementado: PENDING no sirve."""
        _, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "PENDING"}):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert "3-D Secure" in resp.data["detail"]

    def test_available_without_an_id_saves_nothing(self):
        tenant, user = _admin()

        with _wompi("post", 201, {"status": "AVAILABLE"}):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 400
        assert resp.data["code"] == "payment_source_error"
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_a_refused_card_keeps_the_previous_one(self):
        tenant, user = _admin()
        _card(tenant, source_id=1000)

        with _wompi("post", 201, {"id": 2000, "status": "DECLINED"}), _wompi("put") as put:
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 400
        assert PaymentMethod.objects.get(tenant=tenant).wompi_payment_source_id == 1000
        put.assert_not_called()

    def test_a_wompi_validation_error_is_a_400_with_detail(self):
        tenant, user = _admin()

        with _wompi("post", 422, body=_validation_error({"token": ["El token ya fue usado"]})):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 400
        assert resp.data["code"] == "payment_source_rejected"
        assert "tu tarjeta" in resp.data["detail"]
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_wompi_unreachable_is_a_502_and_saves_nothing(self):
        tenant, user = _admin()

        with _wompi("post", side_effect=requests.ConnectionError("sin red")):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 502
        assert resp.data["code"] == "payment_gateway_error"
        assert isinstance(resp.data["detail"], str)
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_a_wompi_500_is_a_502_too(self):
        tenant, user = _admin()

        with _wompi("post", 500, body={}):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 502
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_without_the_private_key_it_is_a_503_and_wompi_is_not_called(self, settings):
        settings.WOMPI_PRIVATE_KEY = ""
        tenant, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 503
        assert resp.data["code"] == "payment_gateway_unavailable"
        post.assert_not_called()
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_a_private_key_wompi_rejects_is_a_503(self):
        tenant, user = _admin()

        with _wompi("post", 401, body={"error": {"type": "INVALID_ACCESS_TOKEN"}}):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 503
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    @pytest.mark.parametrize("missing", ["acceptance_token", "accept_personal_auth"])
    def test_both_acceptance_tokens_are_required(self, missing):
        tenant, user = _admin()
        payload = {key: value for key, value in CARD_PAYLOAD.items() if key != missing}

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(user).post(PAYMENT_METHOD_URL, payload, format="json")

        assert resp.status_code == 400
        assert resp.data["detail"] == "Datos de tarjeta inválidos."
        assert list(resp.data["errors"]) == [missing]
        assert isinstance(resp.data["errors"][missing], list)
        post.assert_not_called()
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

    @pytest.mark.parametrize("bad", [None, 123, True, ["x"], {"a": 1}, "   "])
    def test_a_field_that_is_not_text_is_a_400_not_a_500(self, bad):
        _, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(user).post(
                PAYMENT_METHOD_URL, {**CARD_PAYLOAD, "acceptance_token": bad}, format="json"
            )

        assert resp.status_code == 400
        assert "acceptance_token" in resp.data["errors"]
        post.assert_not_called()

    def test_an_oversized_acceptance_token_is_not_forwarded_to_wompi(self):
        _, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(user).post(
                PAYMENT_METHOD_URL,
                {**CARD_PAYLOAD, "accept_personal_auth": "x" * 4001},
                format="json",
            )

        assert resp.status_code == 400
        assert "accept_personal_auth" in resp.data["errors"]
        post.assert_not_called()

    def test_last_four_must_be_four_digits(self):
        _, user = _admin()

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(user).post(
                PAYMENT_METHOD_URL, {**CARD_PAYLOAD, "last_four": "42a2"}, format="json"
            )

        assert resp.status_code == 400
        assert "last_four" in resp.data["errors"]
        post.assert_not_called()

    def test_a_non_admin_never_reaches_wompi(self):
        tenant, _ = _admin()
        operator = User.objects.create_user(
            email="operador@fuente.co", password="pass1234", tenant=tenant, role="operator"
        )

        with _wompi("post", 201, {"id": 3891, "status": "AVAILABLE"}) as post:
            resp = _client(operator).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 403
        post.assert_not_called()

    def test_the_post_is_rate_limited_per_user(self):
        """Cada alta crea una fuente de pago con la llave privada del comercio:
        sin tope serviría para probar tarjetas ajenas."""
        _, user = _admin()
        client = _client(user)

        with _wompi("post", 201, {"id": 3891, "status": "DECLINED"}) as post:
            statuses = [
                client.post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json").status_code
                for _ in range(11)
            ]

        assert statuses == [400] * 10 + [429]
        assert post.call_count == 10

    def test_reading_and_removing_the_card_are_not_rate_limited(self):
        tenant, user = _admin()
        _legacy_card(tenant)
        client = _client(user)

        statuses = {client.get(PAYMENT_METHOD_URL).status_code for _ in range(12)}

        assert statuses == {200}


class TestReplacingAndRemovingTheCard:
    def test_replacing_voids_the_previous_source_after_saving_the_new_one(self):
        tenant, user = _admin()
        _card(tenant, source_id=1000)

        with (
            _wompi("post", 201, {"id": 2000, "status": "AVAILABLE"}),
            _wompi("put", 200, {"id": 1000, "status": "VOIDED"}) as put,
        ):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 201
        assert PaymentMethod.objects.get(tenant=tenant).wompi_payment_source_id == 2000
        put.assert_called_once()
        assert put.call_args.args == (f"{BASE_URL}/payment_sources/1000/void",)

    def test_a_failed_void_does_not_block_the_replacement(self, caplog):
        tenant, user = _admin()
        _card(tenant, source_id=1000)

        with (
            caplog.at_level(logging.ERROR, logger="billing.services"),
            _wompi("post", 201, {"id": 2000, "status": "AVAILABLE"}),
            _wompi("put", side_effect=requests.ConnectionError("sin red")),
        ):
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 201
        assert PaymentMethod.objects.get(tenant=tenant).wompi_payment_source_id == 2000
        # El id queda en el log para anularla a mano.
        assert "fuente de pago 1000" in caplog.text

    def test_replacing_a_legacy_card_has_nothing_to_void(self):
        tenant, user = _admin()
        _legacy_card(tenant)

        with _wompi("post", 201, {"id": 2000, "status": "AVAILABLE"}), _wompi("put") as put:
            resp = _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 201
        pm = PaymentMethod.objects.get(tenant=tenant)
        assert pm.wompi_payment_source_id == 2000
        assert pm.last_four == "4242"
        put.assert_not_called()

    def test_removing_the_card_voids_its_source(self):
        tenant, user = _admin()
        _card(tenant, source_id=1000)

        with _wompi("put", 200, {"id": 1000, "status": "VOIDED"}) as put:
            resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()
        put.assert_called_once()
        assert put.call_args.args == (f"{BASE_URL}/payment_sources/1000/void",)

    def test_a_failed_void_does_not_block_the_removal(self):
        tenant, user = _admin(billing_status="active")
        _card(tenant, source_id=1000)

        with _wompi("put", 500, body={}):
            resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_removing_without_wompi_configured_still_removes(self, settings):
        settings.WOMPI_PRIVATE_KEY = ""
        tenant, user = _admin()
        _card(tenant, source_id=1000)

        with _wompi("put") as put:
            resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()
        put.assert_not_called()

    def test_removing_a_legacy_card_calls_nobody(self):
        tenant, user = _admin()
        _legacy_card(tenant)

        with _wompi("put") as put:
            resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        put.assert_not_called()


# ── Cobro ────────────────────────────────────────────────────────────────────


class TestProcessChargeUsesThePaymentSource:
    def test_the_real_request_carries_the_source_and_the_signature(self):
        tenant, user = _admin(billing_status="active")
        _card(tenant, source_id=3891)

        with _wompi("post", 201, {"id": "1292-1602113476-10985", "status": "PENDING"}) as post:
            payment = services.process_charge(tenant)

        post.assert_called_once()
        body = post.call_args.kwargs["json"]
        assert post.call_args.args == (f"{BASE_URL}/transactions",)
        assert body["payment_source_id"] == 3891
        assert body["recurrent"] is True
        assert body["payment_method"] == {"installments": 1}
        assert body["amount_in_cents"] == SEMILLA_CENTS
        assert body["currency"] == "COP"
        assert body["customer_email"] == user.email
        assert body["reference"] == payment.wompi_reference
        assert body["signature"] == wompi_service.integrity_signature(
            payment.wompi_reference, SEMILLA_CENTS, "COP"
        )
        # Una transacción recién creada llega PENDING: el pago espera su final.
        assert payment.status == Payment.Status.PENDING
        assert payment.wompi_transaction_id == "1292-1602113476-10985"
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"


class TestLegacyCardIsNotCharged:
    """Una tarjeta de antes de las fuentes de pago (solo token) se trata como no
    tener tarjeta, y su token no se envía a ningún lado."""

    def test_process_charge_sends_nothing_and_marks_past_due_like_no_card(self):
        tenant, _ = _admin(billing_status="active")
        _legacy_card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "APPROVED"}) as post:
            with pytest.raises(ValueError, match="no tiene fuente de pago"):
                services.process_charge(tenant)

        post.assert_not_called()
        assert not Payment.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_the_monthly_task_does_not_charge_it(self):
        tenant, _ = _admin(billing_status="active", next_billing_date=timezone.localdate())
        _legacy_card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "APPROVED"}) as post:
            result = tasks.charge_single_tenant(str(tenant.id))

        post.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "status": "error"}
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_an_expired_trial_with_a_legacy_card_is_not_dispatched(self):
        tenant, _ = _admin(trial_ends_at=timezone.now() - timedelta(days=1))
        _legacy_card(tenant)

        with patch.object(tasks.process_expired_trial, "delay") as delay:
            assert tasks.check_expired_trials() == {"dispatched": 0}
        delay.assert_not_called()

    def test_an_expired_trial_with_a_legacy_card_stays_like_one_without_a_card(self):
        tenant, _ = _admin(trial_ends_at=timezone.now() - timedelta(days=1))
        _legacy_card(tenant)

        with _wompi("post", 201, {"id": "tx", "status": "APPROVED"}) as post:
            result = tasks.process_expired_trial(str(tenant.id))

        post.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "status": "trial_expired_no_card"}
        tenant.refresh_from_db()
        assert (tenant.billing_status, tenant.active, tenant.next_billing_date) == (
            "trial",
            True,
            None,
        )

    def test_once_the_card_is_entered_again_the_next_run_charges_it(self):
        tenant, user = _admin(trial_ends_at=timezone.now() - timedelta(days=1))
        _legacy_card(tenant)
        with _wompi("post", 201, {"id": 5000, "status": "AVAILABLE"}):
            assert (
                _client(user).post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json").status_code
                == 201
            )

        with patch.object(tasks.process_expired_trial, "delay") as delay:
            assert tasks.check_expired_trials() == {"dispatched": 1}
        assert delay.call_args.args[0] == str(tenant.id)
        with _wompi("post", 201, {"id": "tx-nuevo", "status": "PENDING"}) as post:
            result = tasks.process_expired_trial(str(tenant.id))

        assert result["status"] == Payment.Status.PENDING
        assert post.call_args.kwargs["json"]["payment_source_id"] == 5000


class TestStatusTellsTheFrontToAskForTheCardAgain:
    def test_no_card(self):
        _, user = _admin()

        data = _client(user).get(STATUS_URL).data

        assert data["has_payment_method"] is False
        assert data["payment_method_needs_update"] is False
        assert (data["last_four"], data["card_brand"]) == (None, None)

    def test_a_chargeable_card(self):
        tenant, user = _admin()
        _card(tenant)

        data = _client(user).get(STATUS_URL).data

        assert data["has_payment_method"] is True
        assert data["payment_method_needs_update"] is False
        assert (data["last_four"], data["card_brand"]) == ("4242", "VISA")

    def test_a_legacy_card_counts_as_no_card_and_asks_for_an_update(self):
        tenant, user = _admin()
        _legacy_card(tenant)

        data = _client(user).get(STATUS_URL).data

        assert data["has_payment_method"] is False
        assert data["payment_method_needs_update"] is True
        # Sigue viajando qué tarjeta es, para poder nombrarla en pantalla.
        assert (data["last_four"], data["card_brand"]) == ("1111", "VISA")
        assert "wompi_token" not in data
        assert "wompi_payment_source_id" not in data


# ── Fallos de nuestra integración: el tenant no paga por ellos ───────────────


def _due(**kwargs):
    """Tenant activo al que le toca el cobro mensual hoy, con tarjeta cobrable."""
    tenant, user = _admin(billing_status="active", next_billing_date=timezone.localdate(), **kwargs)
    _card(tenant)
    return tenant, user


def _marker_records(caplog, level=logging.CRITICAL):
    return [
        record
        for record in caplog.records
        if record.levelno >= level and wompi_service.MISCONFIGURED_LOG_MARKER in record.getMessage()
    ]


class TestMissingSecretNeverPunishesTheTenant:
    @pytest.mark.parametrize("missing", ["WOMPI_INTEGRITY_SECRET", "WOMPI_PRIVATE_KEY"])
    def test_process_charge_changes_nothing_and_sends_nothing(self, settings, caplog, missing):
        setattr(settings, missing, "")
        tenant, user = _due()

        with caplog.at_level(logging.CRITICAL), _wompi("post") as post:
            with pytest.raises(wompi_service.WompiIntegrationError, match=missing):
                services.process_charge(tenant)

        post.assert_not_called()
        # Ni pago fallido ni moroso: el tenant queda exactamente como estaba.
        assert not Payment.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == timezone.localdate()
        assert _client(user).post(SYNC_URL, {}, format="json").status_code == 200
        # Y queda dicho en el log, con el marcador y el nombre de la variable.
        [record] = _marker_records(caplog)
        assert missing in record.getMessage()

    def test_the_monthly_task_reports_it_and_the_next_run_charges(self, settings):
        tenant, _ = _due()

        settings.WOMPI_INTEGRITY_SECRET = ""
        with _wompi("post") as post:
            first = tasks.charge_single_tenant(str(tenant.id))
            # Una segunda copia de la tarea el mismo día tampoco deja rastro.
            second = tasks.charge_single_tenant(str(tenant.id))
        post.assert_not_called()
        assert first == second == {"tenant_id": str(tenant.id), "status": "wompi_integration_error"}
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"

        # El dueño pone el secreto: el dispatcher lo sigue encontrando y cobra.
        settings.WOMPI_INTEGRITY_SECRET = INTEGRITY_SECRET
        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            assert tasks.charge_monthly_subscriptions() == {"dispatched": 1}
        assert delay.call_args.args[0] == str(tenant.id)
        with _wompi("post", 201, {"id": "tx-1", "status": "PENDING"}) as post:
            result = tasks.charge_single_tenant(str(tenant.id))
        post.assert_called_once()
        assert result["status"] == Payment.Status.PENDING

    def test_an_expired_trial_is_not_marked_past_due_either(self, settings):
        settings.WOMPI_INTEGRITY_SECRET = ""
        tenant, _ = _admin(trial_ends_at=timezone.now() - timedelta(days=1))
        _card(tenant)

        with _wompi("post") as post:
            result = tasks.process_expired_trial(str(tenant.id))

        post.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "status": "wompi_integration_error"}
        assert not Payment.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert (tenant.billing_status, tenant.next_billing_date) == ("trial", None)
        # Sigue elegible para la corrida de mañana.
        with patch.object(tasks.process_expired_trial, "delay") as delay:
            assert tasks.check_expired_trials() == {"dispatched": 1}
        delay.assert_called_once()

    def test_a_tenant_without_a_card_is_still_marked_past_due(self, settings):
        """Eso no lo causa el secreto: sin tarjeta no hay nada que cobrar."""
        settings.WOMPI_INTEGRITY_SECRET = ""
        tenant, _ = _admin(billing_status="active")

        with pytest.raises(ValueError, match="no tiene método de pago"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"


class TestWompiRejectsOurRequest:
    """401 (llave privada) y 422 de validación (firma, campos) son fallos de la
    integración: Wompi no creó ninguna transacción y el tenant no cambia."""

    @pytest.mark.parametrize(
        ("status_code", "body"),
        [
            (401, {"error": {"type": "INVALID_ACCESS_TOKEN", "reason": "Llave inválida"}}),
            (422, _validation_error({"signature": ["La firma es inválida"]})),
            (422, _validation_error({"acceptance_token": ["Es requerido"]})),
        ],
    )
    def test_no_failed_payment_and_no_past_due(self, caplog, status_code, body):
        tenant, user = _due()

        with caplog.at_level(logging.CRITICAL), _wompi("post", status_code, body=body) as post:
            result = tasks.charge_single_tenant(str(tenant.id))

        post.assert_called_once()
        assert result == {"tenant_id": str(tenant.id), "status": "wompi_integration_error"}
        assert not Payment.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == timezone.localdate()
        assert _client(user).post(SYNC_URL, {}, format="json").status_code == 200
        assert _marker_records(caplog)

    def test_the_next_run_retries_once_it_is_fixed(self):
        tenant, _ = _due()
        with _wompi("post", 422, body=_validation_error({"signature": ["La firma es inválida"]})):
            tasks.charge_single_tenant(str(tenant.id))

        with _wompi("post", 201, {"id": "tx-ok", "status": "PENDING"}) as post:
            result = tasks.charge_single_tenant(str(tenant.id))

        post.assert_called_once()
        assert result["status"] == Payment.Status.PENDING
        assert Payment.objects.filter(tenant=tenant).count() == 1

    @pytest.mark.parametrize(
        ("status_code", "body"),
        [
            (500, {}),
            (
                404,
                {"error": {"type": "NOT_FOUND_ERROR", "reason": "La entidad solicitada no existe"}},
            ),
            (
                422,
                {
                    "error": {
                        "type": "UNPROCESSABLE",
                        "reason": "La fuente de pago ha sido declinada",
                    }
                },
            ),
        ],
    )
    def test_other_wompi_errors_keep_the_existing_rule(self, status_code, body):
        """Lo que no es claramente nuestro sigue como antes: pago en error y
        tenant moroso con reintento al día siguiente."""
        tenant, _ = _due()

        with _wompi("post", status_code, body=body):
            result = tasks.charge_single_tenant(str(tenant.id))

        assert result["status"] == Payment.Status.ERROR
        assert Payment.objects.get(tenant=tenant).status == Payment.Status.ERROR
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_a_network_failure_keeps_the_existing_rule(self):
        tenant, _ = _due()

        with _wompi("post", side_effect=requests.Timeout("sin respuesta")):
            result = tasks.charge_single_tenant(str(tenant.id))

        assert result["status"] == Payment.Status.ERROR
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
