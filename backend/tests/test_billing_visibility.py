"""Quién ve la tarjeta y los pagos del tenant.

`GET billing/payments/` y `GET billing/payment-method/` pedían solo
`IsAuthenticated`: un Operario o un Colaborador leían el historial de pagos y la
marca y los últimos 4 dígitos de la tarjeta. Ahora son del administrador.
`GET billing/status/` sigue abierto a todo rol, porque de ahí salen el plan, los
topes y los módulos, pero a quien no es admin le llega sin los datos de la
tarjeta ni los pagos recientes.
"""

from datetime import date, timedelta

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import Payment, PaymentMethod
from core.models import Tenant

PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"
PAYMENTS_URL = "/api/v1/billing/payments/"
STATUS_URL = "/api/v1/billing/status/"

NON_ADMIN_ROLES = [User.Role.OPERATOR, User.Role.READONLY]

# Lo que el cliente lee de `status/` para decidir menú, rutas, topes y avisos
# (`computeModuleAccess`, `useTrialGuard`, `resolvePlanLimit` en terracore-front).
GATING_FIELDS = [
    "plan",
    "operation_type",
    "limits",
    "tools_enabled",
    "import_limits",
    "is_trial",
    "trial_ends_at",
    "trial_expired",
    "days_remaining",
    "active",
    "billing_status",
    "next_billing_date",
    "has_payment_method",
    "payment_method_needs_update",
    "cancellation_requested_at",
    "cancellation_effective_at",
    "referral_code",
    "referral_editable",
]


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.fixture
def tenant(db):
    """Un tenant con tarjeta cobrable y un pago aprobado."""
    tenant = Tenant.objects.create(
        name="Finca Pagos", plan=Tenant.Plan.PROFESIONAL, billing_status="active"
    )
    PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test_visibility",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )
    Payment.objects.create(
        tenant=tenant,
        amount_in_cents=25_000_000,
        status=Payment.Status.APPROVED,
        wompi_reference="TC-VISIBILITY-1",
        period_start=date.today(),
        period_end=date.today() + timedelta(days=30),
    )
    return tenant


def _user(tenant, role):
    return User.objects.create_user(
        email=f"{role}@pagos.co", password="pass1234", tenant=tenant, role=role
    )


class TestPaymentHistory:
    def test_admin_reads_the_history(self, tenant):
        resp = _client(_user(tenant, User.Role.ADMIN)).get(PAYMENTS_URL)

        assert resp.status_code == 200
        assert [p["wompi_reference"] for p in resp.data["results"]] == ["TC-VISIBILITY-1"]

    @pytest.mark.parametrize("role", NON_ADMIN_ROLES)
    def test_other_roles_are_refused(self, tenant, role):
        resp = _client(_user(tenant, role)).get(PAYMENTS_URL)

        assert resp.status_code == 403
        assert resp.json() == {"detail": "No tienes permiso para realizar esta acción."}
        assert "TC-VISIBILITY-1" not in resp.content.decode()

    def test_anonymous_is_refused(self, tenant):
        assert APIClient().get(PAYMENTS_URL).status_code == 401


class TestPaymentMethodRead:
    def test_admin_reads_the_card(self, tenant):
        resp = _client(_user(tenant, User.Role.ADMIN)).get(PAYMENT_METHOD_URL)

        assert resp.status_code == 200
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"

    @pytest.mark.parametrize("role", NON_ADMIN_ROLES)
    def test_other_roles_are_refused(self, tenant, role):
        resp = _client(_user(tenant, role)).get(PAYMENT_METHOD_URL)

        assert resp.status_code == 403
        body = resp.content.decode()
        assert "4242" not in body
        assert "VISA" not in body

    @pytest.mark.parametrize("role", NON_ADMIN_ROLES)
    def test_other_roles_still_cannot_write_it(self, tenant, role):
        client = _client(_user(tenant, role))

        assert client.post(PAYMENT_METHOD_URL, {}, format="json").status_code == 403
        assert client.delete(PAYMENT_METHOD_URL).status_code == 403
        assert PaymentMethod.objects.filter(tenant=tenant).exists()


class TestStatus:
    def test_admin_gets_the_card_and_the_recent_payments(self, tenant):
        resp = _client(_user(tenant, User.Role.ADMIN)).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert [p["wompi_reference"] for p in resp.data["recent_payments"]] == ["TC-VISIBILITY-1"]

    @pytest.mark.parametrize("role", NON_ADMIN_ROLES)
    def test_other_roles_read_it_without_card_or_payments(self, tenant, role):
        resp = _client(_user(tenant, role)).get(STATUS_URL)

        assert resp.status_code == 200
        # Las claves siguen ahí, vacías: un cliente anterior espera encontrarlas.
        assert resp.data["last_four"] is None
        assert resp.data["card_brand"] is None
        assert resp.data["recent_payments"] == []
        body = resp.content.decode()
        assert "4242" not in body
        assert "VISA" not in body
        assert "TC-VISIBILITY-1" not in body

    @pytest.mark.parametrize("role", NON_ADMIN_ROLES)
    def test_other_roles_keep_every_field_the_client_gates_on(self, tenant, role):
        admin_user, other_user = _user(tenant, User.Role.ADMIN), _user(tenant, role)
        admin = _client(admin_user).get(STATUS_URL).data
        other = _client(other_user).get(STATUS_URL).data

        assert set(other) == set(admin)
        for field in GATING_FIELDS:
            assert other[field] == admin[field], field
        # Que hay una tarjeta cobrable no es un dato de la tarjeta: lo usan los
        # avisos de la prueba.
        assert other["has_payment_method"] is True
