"""Tests for exports/ plan gating (IsProfessionalOrEnterprise)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

REQUEST_URL = "/api/v1/exports/request/"
CHECK_URL = "/api/v1/exports/check/?module=insumos"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _admin(plan, trial=False):
    # El plan vive solo en `Tenant.plan`. Un trial no es un plan: es un tenant
    # con `trial_ends_at` en el futuro, y se gatea por el plan que está probando.
    tenant = Tenant.objects.create(
        name=f"Farm-{plan}",
        plan=plan,
        trial_ends_at=timezone.now() + timedelta(days=14) if trial else None,
    )
    user = User.objects.create_user(
        email=f"admin-{plan}@farm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


@pytest.mark.django_db
def test_export_request_forbidden_for_semilla_trial():
    _, user = _admin(Tenant.Plan.SEMILLA, trial=True)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_request_forbidden_for_semilla_plan():
    _, user = _admin(Tenant.Plan.SEMILLA)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_request_allowed_for_profesional_plan():
    _, user = _admin(Tenant.Plan.PROFESIONAL)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 201


@pytest.mark.django_db
def test_export_check_forbidden_for_semilla_trial():
    _, user = _admin(Tenant.Plan.SEMILLA, trial=True)
    resp = _client(user).get(CHECK_URL)
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_check_allowed_for_enterprise_plan():
    _, user = _admin(Tenant.Plan.ENTERPRISE)
    resp = _client(user).get(CHECK_URL)
    assert resp.status_code == 200


# ── Flujo completo: request → approve/reject → check → consume ────────────────

APPROVE_URL = "/api/v1/exports/{pk}/approve/"
REJECT_URL = "/api/v1/exports/{pk}/reject/"
CONSUME_URL = "/api/v1/exports/{pk}/consume/"


def _operator(tenant):
    return User.objects.create_user(
        email=f"op-{tenant.id}@farm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )


def _readonly(tenant):
    return User.objects.create_user(
        email=f"ro-{tenant.id}@farm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.READONLY,
    )


def _request_export(client, module="insumos", row_count=3):
    resp = client.post(REQUEST_URL, {"module": module, "row_count": row_count}, format="json")
    assert resp.status_code == 201, resp.data
    return resp.data["id"]


@pytest.mark.django_db
class TestExportRequestValidation:
    def test_invalid_module_returns_400(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(REQUEST_URL, {"module": "nope", "row_count": 1}, format="json")
        assert resp.status_code == 400

    def test_negative_row_count_returns_400(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(
            REQUEST_URL, {"module": "insumos", "row_count": -1}, format="json"
        )
        assert resp.status_code == 400

    def test_non_numeric_row_count_returns_400(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(
            REQUEST_URL, {"module": "insumos", "row_count": "x"}, format="json"
        )
        assert resp.status_code == 400


@pytest.mark.django_db
class TestExportApprovalFlow:
    def test_admin_approves_then_operator_can_check_and_consume(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        operator = _operator(tenant)

        pk = _request_export(_client(operator))

        approve = _client(admin).patch(APPROVE_URL.format(pk=pk))
        assert approve.status_code == 200

        check = _client(operator).get(CHECK_URL)
        assert check.data["approved"] is True
        assert check.data["id"] == pk

        consume = _client(operator).post(CONSUME_URL.format(pk=pk))
        assert consume.status_code == 200

        # Ya consumida: no se puede consumir de nuevo.
        again = _client(operator).post(CONSUME_URL.format(pk=pk))
        assert again.status_code == 404

    def test_operator_cannot_approve(self):
        tenant, _ = _admin(Tenant.Plan.PROFESIONAL)
        operator = _operator(tenant)
        pk = _request_export(_client(operator))

        resp = _client(operator).patch(APPROVE_URL.format(pk=pk))
        assert resp.status_code == 403

    def test_admin_rejects(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        operator = _operator(tenant)
        pk = _request_export(_client(operator))

        resp = _client(admin).patch(REJECT_URL.format(pk=pk))
        assert resp.status_code == 200

        # Rechazada no aparece como aprobada.
        check = _client(operator).get(CHECK_URL)
        assert check.data["approved"] is False

    def test_cannot_approve_a_non_pending_request(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        pk = _request_export(_client(admin))
        _client(admin).patch(APPROVE_URL.format(pk=pk))

        # Segunda aprobación: ya no está pendiente.
        resp = _client(admin).patch(APPROVE_URL.format(pk=pk))
        assert resp.status_code == 400

    def test_approve_missing_request_returns_404(self):
        import uuid

        _, admin = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(admin).patch(APPROVE_URL.format(pk=uuid.uuid4()))
        assert resp.status_code == 404

    def test_tenant_isolation_on_approve(self):
        tenant_a, admin_a = _admin(Tenant.Plan.PROFESIONAL)
        _, admin_b = _admin(Tenant.Plan.ENTERPRISE)
        pk = _request_export(_client(admin_a))

        # Admin de otro tenant no ve la solicitud.
        resp = _client(admin_b).patch(APPROVE_URL.format(pk=pk))
        assert resp.status_code == 404


# ── Rol Colaborador (readonly): el front lo bloquea (useRole.ts), el back debe
# alinearse (Audit 2.13). admin/operator siguen autorizados en los 5 endpoints. ──


@pytest.mark.django_db
class TestExportReadonlyRoleGating:
    def test_readonly_cannot_request(self):
        tenant, _ = _admin(Tenant.Plan.PROFESIONAL)
        readonly = _readonly(tenant)
        resp = _client(readonly).post(
            REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
        )
        assert resp.status_code == 403
        assert isinstance(resp.data["detail"], str)

    def test_readonly_cannot_check(self):
        tenant, _ = _admin(Tenant.Plan.PROFESIONAL)
        readonly = _readonly(tenant)
        resp = _client(readonly).get(CHECK_URL)
        assert resp.status_code == 403

    def test_readonly_cannot_approve(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        readonly = _readonly(tenant)
        pk = _request_export(_client(admin))
        resp = _client(readonly).patch(APPROVE_URL.format(pk=pk))
        assert resp.status_code == 403

    def test_readonly_cannot_reject(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        readonly = _readonly(tenant)
        pk = _request_export(_client(admin))
        resp = _client(readonly).patch(REJECT_URL.format(pk=pk))
        assert resp.status_code == 403

    def test_readonly_cannot_consume_even_an_approved_request(self):
        """Una solicitud creada y aprobada para un admin/operator antes de este
        cambio (o por otro usuario del mismo tenant) tampoco la puede consumir
        un Colaborador: el rol bloquea el endpoint entero, no solo la creación.
        """
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        readonly = _readonly(tenant)
        pk = _request_export(_client(admin))
        _client(admin).patch(APPROVE_URL.format(pk=pk))

        resp = _client(readonly).post(CONSUME_URL.format(pk=pk))
        assert resp.status_code == 403

    def test_admin_and_operator_still_allowed(self):
        tenant, admin = _admin(Tenant.Plan.PROFESIONAL)
        operator = _operator(tenant)

        assert _client(admin).get(CHECK_URL).status_code == 200
        assert _client(operator).get(CHECK_URL).status_code == 200


# ── Enterprise: the administrator exports without approval ────────────────────


@pytest.mark.django_db
class TestPlanAdminExportsWithoutApproval:
    def test_check_hands_an_approved_export_and_consume_closes_it(self):
        from exports.models import ExportRequest
        from notifications.models import Notification

        _, admin = _admin(Tenant.Plan.ENTERPRISE)
        client = _client(admin)

        resp = client.get(CHECK_URL)
        assert resp.status_code == 200
        assert resp.data["approved"] is True
        export = ExportRequest.objects.get(pk=resp.data["id"])
        assert export.status == ExportRequest.Status.APPROVED
        assert export.requested_by == admin
        assert export.approved_at is not None
        assert not Notification.objects.filter(tenant=admin.tenant).exists()

        assert client.post(CONSUME_URL.format(pk=export.pk)).status_code == 200
        export.refresh_from_db()
        assert export.status == ExportRequest.Status.CONSUMED

    def test_request_is_born_approved(self):
        _, admin = _admin(Tenant.Plan.ENTERPRISE)
        resp = _client(admin).post(
            REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
        )
        assert resp.status_code == 201
        assert resp.data["approved"] is True

    def test_enterprise_operator_still_needs_approval(self):
        tenant, _ = _admin(Tenant.Plan.ENTERPRISE)
        operator = _client(_operator(tenant))
        assert operator.get(CHECK_URL).data == {"approved": False, "id": None}
        resp = operator.post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
        assert resp.data["approved"] is False

    def test_profesional_admin_exports_without_approval_too(self):
        _, admin = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(admin).get(CHECK_URL)
        assert resp.data["approved"] is True
        assert resp.data["id"] is not None

    def test_profesional_operator_still_needs_approval(self):
        tenant, _ = _admin(Tenant.Plan.PROFESIONAL)
        operator = _client(_operator(tenant))
        assert operator.get(CHECK_URL).data == {"approved": False, "id": None}

    def test_expired_trial_gets_no_self_approval(self):
        from datetime import timedelta as td

        tenant, admin = _admin(Tenant.Plan.ENTERPRISE)
        tenant.billing_status = "trial"
        tenant.trial_ends_at = timezone.now() - td(days=1)
        tenant.save()
        assert _client(admin).get(CHECK_URL).data == {"approved": False, "id": None}
