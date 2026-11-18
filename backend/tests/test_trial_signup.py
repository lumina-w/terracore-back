"""La prueba de 14 días corre desde el registro, sin tarjeta.

Antes `Tenant.trial_ends_at` solo lo fijaba la primera tarjeta
(`billing.services.save_payment_method`). Quien se registraba y nunca agregaba
una quedaba en `trial` con `trial_ends_at` nulo: la prueba no vencía nunca y
`TrialExpiredMiddleware` no lo pasaba a solo lectura. La landing promete "14
días sin tarjeta".

Y el día 14 sin tarjeta el tenant no se desactiva: sigue `active=True`, en
`trial` con la prueba vencida y en solo lectura. Antes `process_expired_trial`
lo pasaba a `active=False` y `cancelled`, y perdía hasta la lectura.

Los tenants se construyen por el flujo real (el endpoint de registro, el de
Google), con el reloj de Django fijo.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import services, tasks
from billing.models import LicenseCode
from core.models import Tenant

pytestmark = pytest.mark.django_db

REGISTER_URL = "/api/v1/auth/register/"
GOOGLE_URL = "/api/v1/auth/google/"
PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"
STATUS_URL = "/api/v1/billing/status/"
ANIMALS_URL = "/api/v1/animals/"

GOOGLE_CLIENT = "terracore.apps.googleusercontent.com"
SIGNUP = datetime(2026, 9, 1, 15, 0, tzinfo=UTC)

_REGISTER = {
    "email": "owner@trialsignup.example.com",
    "password": "ValidPass1!",
    "full_name": "Trial Signup",
    "farm_name": "Finca Trial Signup",
}
_CARD = {
    "wompi_token": "tok_test",
    "last_four": "4242",
    "card_brand": "visa",
    "acceptance_token": "acceptance-token",
    "accept_personal_auth": "personal-auth-token",
}


def _add_card(user):
    """Alta de tarjeta por la vista real; Wompi crea la fuente de pago (mock)."""
    with patch.object(
        services.wompi_service,
        "create_payment_source",
        return_value={"id": 3891, "status": "AVAILABLE"},
    ):
        return _client(user).post(PAYMENT_METHOD_URL, _CARD, format="json")


def _at(moment):
    """Fija el reloj de Django (`timezone.now`) en `moment`."""
    return patch("django.utils.timezone.now", return_value=moment)


def _register(**extra):
    with _at(SIGNUP):
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, **extra}, format="json")
    assert resp.status_code == 201, resp.data
    user = User.objects.get(email=_REGISTER["email"])
    # Confirmar el email no toca la prueba: se activa directo para usar la API.
    User.objects.filter(pk=user.pk).update(is_active=True)
    user.refresh_from_db()
    return user.tenant, user


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


class _Resp:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def json(self):
        return self._payload


def _google_get(email):
    def _get(url, **kwargs):
        if "tokeninfo" in url:
            return _Resp({"aud": GOOGLE_CLIENT, "email": email, "email_verified": "true"})
        return _Resp({"name": "Ana Prueba"})

    return _get


class TestSignupStartsTheTrial:
    def test_register_without_license_sets_the_tenant_trial_end(self, mailoutbox):
        tenant, user = _register()

        assert tenant.billing_status == "trial"
        assert tenant.trial_ends_at == SIGNUP + timedelta(days=14)
        # La misma fecha que ya guardaba el usuario.
        assert tenant.trial_ends_at == user.trial_end_date

    def test_google_signup_sets_the_tenant_trial_end(self, settings):
        settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [GOOGLE_CLIENT]
        email = "ana@trialsignup.example.com"

        with (
            _at(SIGNUP),
            patch("accounts.serializers.http_requests.get", _google_get(email)),
        ):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 200

        user = User.objects.get(email=email)
        assert user.tenant.billing_status == "trial"
        assert user.tenant.trial_ends_at == SIGNUP + timedelta(days=14)
        assert user.tenant.trial_ends_at == user.trial_end_date

    def test_register_with_license_opens_no_trial(self, mailoutbox):
        license_code = LicenseCode.generate(LicenseCode.Plan.PROFESIONAL)

        tenant, _ = _register(license_code=license_code.code)

        assert (tenant.billing_status, tenant.trial_ends_at) == ("active", None)
        with (
            patch.object(tasks.process_expired_trial, "delay") as delay,
            _at(SIGNUP + timedelta(days=30)),
        ):
            assert tasks.check_expired_trials() == {"dispatched": 0}
        delay.assert_not_called()

    def test_adding_a_card_later_does_not_restart_the_trial(self, mailoutbox):
        tenant, user = _register()

        with _at(SIGNUP + timedelta(days=3)):
            resp = _add_card(user)
        assert resp.status_code == 201

        tenant.refresh_from_db()
        assert tenant.trial_ends_at == SIGNUP + timedelta(days=14)


class TestDay15WithoutACard:
    DAY_15 = SIGNUP + timedelta(days=15)

    def test_the_account_is_read_only_but_still_readable(self, mailoutbox):
        tenant, user = _register()
        client = _client(user)

        with _at(self.DAY_15):
            with patch.object(tasks.process_expired_trial, "delay") as delay:
                assert tasks.check_expired_trials() == {"dispatched": 0}
            delay.assert_not_called()
            result = tasks.process_expired_trial(str(tenant.id))

            read = client.get(ANIMALS_URL)
            write = client.post(ANIMALS_URL, {"name": "Vaca 1"}, format="json")
            status = client.get(STATUS_URL)

        assert result["status"] == "trial_expired_no_card"
        tenant.refresh_from_db()
        assert (tenant.active, tenant.billing_status) == (True, "trial")

        assert read.status_code == 200
        assert write.status_code == 403
        assert write.json()["billing_status"] == "trial"
        assert status.status_code == 200
        assert status.data["trial_expired"] is True
        assert status.data["active"] is True

    def test_a_card_added_after_expiry_is_charged_by_the_next_daily_run(self, mailoutbox):
        tenant, user = _register()

        with _at(self.DAY_15):
            resp = _add_card(user)
            assert resp.status_code == 201

            with patch.object(tasks.process_expired_trial, "delay") as delay:
                assert tasks.check_expired_trials() == {"dispatched": 1}
            assert delay.call_args.args[0] == str(tenant.id)

            with patch.object(
                services.wompi_service,
                "charge_payment_source",
                return_value={"id": "wompi-tx-trial", "status": "APPROVED"},
            ):
                result = tasks.process_expired_trial(str(tenant.id))

        assert result["status"] == "approved"
        tenant.refresh_from_db()
        assert (tenant.billing_status, tenant.trial_ends_at) == ("active", None)


class TestEveryTrialHasAnEndDate:
    """Ninguna prueba queda sin fecha: sin ella no vence, `TrialExpiredMiddleware`
    no pasa la cuenta a solo lectura y el cliente no puede contar los días.
    `Tenant.save` la abre para cualquier alta y la base rechaza lo que lo salta."""

    def test_a_tenant_created_outside_the_signup_gets_its_trial(self):
        with _at(SIGNUP):
            tenant = Tenant.objects.create(name="Fuera del registro")

        tenant.refresh_from_db()
        assert tenant.billing_status == "trial"
        assert tenant.trial_ends_at == SIGNUP + timedelta(days=14)

    def test_saving_only_other_fields_still_stores_the_date(self):
        tenant = Tenant.objects.create(name="Parcial")
        tenant.trial_ends_at = None

        with _at(SIGNUP):
            tenant.save(update_fields=["name"])

        tenant.refresh_from_db()
        assert tenant.trial_ends_at == SIGNUP + timedelta(days=14)

    def test_the_database_refuses_a_trial_without_date(self):
        from django.db import IntegrityError, transaction

        tenant = Tenant.objects.create(name="Sin fecha")

        with pytest.raises(IntegrityError), transaction.atomic():
            Tenant.objects.filter(pk=tenant.pk).update(trial_ends_at=None)

    def test_an_account_out_of_the_trial_keeps_no_date(self):
        tenant = Tenant.objects.create(name="Pagada")
        Tenant.objects.filter(pk=tenant.pk).update(billing_status="active", trial_ends_at=None)

        tenant.refresh_from_db()
        tenant.save()
        tenant.refresh_from_db()
        assert tenant.trial_ends_at is None

    def test_the_first_card_does_not_move_a_running_trial(self):
        with _at(SIGNUP):
            tenant = Tenant.objects.create(name="Con tarjeta")

        with _at(SIGNUP + timedelta(days=5)):
            services.save_payment_method(tenant, "tok_test", "4242", "visa", payment_source_id=3891)

        tenant.refresh_from_db()
        assert tenant.trial_ends_at == SIGNUP + timedelta(days=14)

    def test_status_always_sends_the_end_date_of_a_trial(self):
        tenant = Tenant.objects.create(name="Estado")
        user = User.objects.create_user(
            email="admin@estado.example.com",
            password="ValidPass1!",
            full_name="Admin Estado",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        client = APIClient()
        token = CustomTokenObtainPairSerializer.get_token(user)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")

        body = client.get(STATUS_URL).json()

        assert body["billing_status"] == "trial"
        assert body["is_trial"] is True
        assert body["trial_ends_at"] is not None
        assert body["days_remaining"] is not None
