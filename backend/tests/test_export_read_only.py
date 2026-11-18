"""El flujo de exportación en cada estado de la cuenta.

`TrialExpiredMiddleware` deja en solo lectura a una cuenta morosa, cancelada o
con la prueba vencida sin tarjeta, y con eso bloqueaba también las cuatro
escrituras del flujo de exportación (pedir, aprobar, rechazar, consumir): la
cuenta podía leer sus datos pero no llevárselos. Ahora una cuenta `past_due` o
`cancelled` conserva ese flujo, y solo ese; todo lo demás sigue igual:

| Estado                                   | Exporta | Otras escrituras |
|------------------------------------------|---------|------------------|
| activa, o en prueba vigente              | sí      | sí               |
| activa con cancelación programada        | sí      | sí               |
| `past_due` (morosa)                      | sí      | no               |
| `cancelled` (cancelación ya aplicada)    | sí      | no               |
| prueba vencida sin tarjeta               | no      | no               |
| inactiva (`active=False`)                | no      | no (ni lecturas) |

"Exporta" es siempre con las reglas del flujo: plan Profesional o Enterprise
(Semilla no exporta en ningún estado), rol Admin u Operador para pedir y
consumir, Admin para aprobar o rechazar, y una solicitud aprobada para consumir.
"""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import services
from core.models import Tenant
from exports.models import ExportRequest

REQUEST_URL = "/api/v1/exports/request/"
CHECK_URL = "/api/v1/exports/check/?module=insumos"
APPROVE_URL = "/api/v1/exports/{pk}/approve/"
REJECT_URL = "/api/v1/exports/{pk}/reject/"
CONSUME_URL = "/api/v1/exports/{pk}/consume/"
ANIMALS_URL = "/api/v1/animals/"
STATUS_URL = "/api/v1/billing/status/"

READ_ONLY_MSG = "Tu acceso es de solo lectura. Actualiza tu método de pago para continuar."

# Estados de solo lectura que conservan el flujo de exportación.
EXPORTING_READ_ONLY = ["past_due", "cancelled"]


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _tenant(state, plan=Tenant.Plan.PROFESIONAL):
    """Un tenant en uno de los estados de la tabla de arriba."""
    now = timezone.now()
    fields = {
        "active": {"billing_status": "active"},
        "trial": {"billing_status": "trial", "trial_ends_at": now + timedelta(days=5)},
        "scheduled_cancellation": {
            "billing_status": "active",
            "cancellation_requested_at": now,
            "cancellation_effective_at": timezone.localdate() + timedelta(days=30),
        },
        "past_due": {"billing_status": "past_due"},
        "cancelled": {"billing_status": "cancelled"},
        "trial_expired": {"billing_status": "trial", "trial_ends_at": now - timedelta(days=1)},
        "inactive": {"billing_status": "cancelled", "active": False},
    }[state]
    return Tenant.objects.create(name=f"Finca {state} {uuid.uuid4().hex[:6]}", plan=plan, **fields)


def _user(tenant, role):
    return User.objects.create_user(
        email=f"{role}-{uuid.uuid4().hex[:8]}@export.co",
        password="pass1234",
        tenant=tenant,
        role=role,
    )


def _team(state, plan=Tenant.Plan.PROFESIONAL):
    tenant = _tenant(state, plan)
    return tenant, _user(tenant, User.Role.ADMIN), _user(tenant, User.Role.OPERATOR)


def _pending_request(tenant, user):
    return ExportRequest.objects.create(
        tenant=tenant, requested_by=user, module="insumos", row_count=3
    )


def _approved_request(tenant, user):
    return ExportRequest.objects.create(
        tenant=tenant,
        requested_by=user,
        module="insumos",
        row_count=3,
        status=ExportRequest.Status.APPROVED,
        approved_at=timezone.now(),
    )


def _is_read_only_refusal(resp, billing_status):
    return resp.status_code == 403 and resp.json() == {
        "detail": READ_ONLY_MSG,
        "billing_status": billing_status,
    }


@pytest.mark.django_db
class TestStatesThatWriteNormally:
    """Sin solo lectura no hay nada que exceptuar: el flujo ya funcionaba."""

    @pytest.mark.parametrize("state", ["active", "trial", "scheduled_cancellation"])
    def test_full_flow(self, state):
        tenant, admin, operator = _team(state)

        requested = _client(operator).post(
            REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
        )
        assert requested.status_code == 201
        pk = requested.data["id"]
        assert _client(admin).patch(APPROVE_URL.format(pk=pk)).status_code == 200
        assert _client(operator).post(CONSUME_URL.format(pk=pk)).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("state", EXPORTING_READ_ONLY)
class TestPastDueAndCancelledKeepTheExportFlow:
    def test_request_approve_check_and_consume(self, state):
        tenant, admin, operator = _team(state)

        requested = _client(operator).post(
            REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
        )
        assert requested.status_code == 201, requested.content
        pk = requested.data["id"]

        approved = _client(admin).patch(APPROVE_URL.format(pk=pk))
        assert approved.status_code == 200, approved.content

        check = _client(operator).get(CHECK_URL)
        assert check.data == {"approved": True, "id": pk}

        consumed = _client(operator).post(CONSUME_URL.format(pk=pk))
        assert consumed.status_code == 200, consumed.content
        assert ExportRequest.objects.get(pk=pk).status == ExportRequest.Status.CONSUMED

    def test_admin_can_reject(self, state):
        tenant, admin, operator = _team(state)
        pending = _pending_request(tenant, operator)

        resp = _client(admin).patch(REJECT_URL.format(pk=pending.pk))

        assert resp.status_code == 200
        pending.refresh_from_db()
        assert pending.status == ExportRequest.Status.REJECTED

    # ── Las reglas del flujo siguen siendo las de siempre ─────────────────

    def test_semilla_still_has_no_export(self, state):
        tenant, admin, _ = _team(state, plan=Tenant.Plan.SEMILLA)

        resp = _client(admin).post(
            REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
        )

        assert resp.status_code == 403
        assert resp.json()["code"] == "module_not_available"
        assert not ExportRequest.objects.filter(tenant=tenant).exists()

    def test_readonly_role_still_cannot_request_or_consume(self, state):
        tenant, admin, _ = _team(state)
        readonly = _user(tenant, User.Role.READONLY)
        approved = _approved_request(tenant, admin)
        client = _client(readonly)

        requested = client.post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
        consumed = client.post(CONSUME_URL.format(pk=approved.pk))

        assert requested.status_code == consumed.status_code == 403
        assert "billing_status" not in requested.json()
        approved.refresh_from_db()
        assert approved.status == ExportRequest.Status.APPROVED

    def test_operator_still_cannot_approve_or_reject(self, state):
        tenant, _, operator = _team(state)
        pending = _pending_request(tenant, operator)
        client = _client(operator)

        assert client.patch(APPROVE_URL.format(pk=pending.pk)).status_code == 403
        assert client.patch(REJECT_URL.format(pk=pending.pk)).status_code == 403
        pending.refresh_from_db()
        assert pending.status == ExportRequest.Status.PENDING

    def test_consume_still_needs_an_approval(self, state):
        tenant, _, operator = _team(state)
        pending = _pending_request(tenant, operator)

        resp = _client(operator).post(CONSUME_URL.format(pk=pending.pk))

        assert resp.status_code == 404
        pending.refresh_from_db()
        assert pending.status == ExportRequest.Status.PENDING

    def test_another_tenant_request_is_still_invisible(self, state):
        _, admin, _ = _team(state)
        other_tenant, _, other_operator = _team("active")
        foreign = _pending_request(other_tenant, other_operator)

        resp = _client(admin).patch(APPROVE_URL.format(pk=foreign.pk))

        assert resp.status_code == 404
        foreign.refresh_from_db()
        assert foreign.status == ExportRequest.Status.PENDING

    # ── Y nada más se abre ────────────────────────────────────────────────

    def test_every_other_write_is_still_blocked(self, state):
        tenant, admin, _ = _team(state)
        client = _client(admin)
        pending = _pending_request(tenant, admin)

        refused = [
            client.post(ANIMALS_URL, {"name": "Vaca 1"}, format="json"),
            client.patch(STATUS_URL, {"operation_type": "agricola"}, format="json"),
            client.post("/api/v1/notifications/log-csv/", {}, format="json"),
            client.post("/api/v1/sync/", {}, format="json"),
            # Rutas de exportación con otro método, o que no son del flujo.
            client.put(REQUEST_URL, {}, format="json"),
            client.delete(REQUEST_URL),
            client.post(APPROVE_URL.format(pk=pending.pk)),
            client.delete(CONSUME_URL.format(pk=pending.pk)),
            client.post("/api/v1/exports/check/"),
            client.post("/api/v1/exports/request/extra/"),
            client.patch("/api/v1/exports/not-a-uuid/approve/"),
        ]

        for resp in refused:
            assert _is_read_only_refusal(resp, state), (resp.status_code, resp.content)
        pending.refresh_from_db()
        assert pending.status == ExportRequest.Status.PENDING
        tenant.refresh_from_db()
        assert tenant.operation_type == "mixta"

    def test_reads_still_pass(self, state):
        _, admin, _ = _team(state)

        assert _client(admin).get(ANIMALS_URL).status_code == 200
        assert _client(admin).get(CHECK_URL).status_code == 200


@pytest.mark.django_db
class TestExpiredTrialHasNoExport:
    """Una prueba vencida sin tarjeta nunca fue una suscripción: sigue en solo
    lectura completa, también para un tenant al que le pusieron un plan con
    exportación a mano."""

    def test_the_export_flow_is_blocked_like_any_write(self):
        tenant, admin, operator = _team("trial_expired")
        pending = _pending_request(tenant, operator)
        approved = _approved_request(tenant, operator)

        refused = [
            _client(operator).post(
                REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
            ),
            _client(admin).patch(APPROVE_URL.format(pk=pending.pk)),
            _client(admin).patch(REJECT_URL.format(pk=pending.pk)),
            _client(operator).post(CONSUME_URL.format(pk=approved.pk)),
        ]

        for resp in refused:
            assert _is_read_only_refusal(resp, "trial"), (resp.status_code, resp.content)
        assert ExportRequest.objects.filter(tenant=tenant).count() == 2
        pending.refresh_from_db()
        approved.refresh_from_db()
        assert pending.status == ExportRequest.Status.PENDING
        assert approved.status == ExportRequest.Status.APPROVED

    def test_reads_still_pass(self):
        _, admin, _ = _team("trial_expired")

        assert _client(admin).get(CHECK_URL).status_code == 200


@pytest.mark.django_db
class TestInactiveTenantHasNoExport:
    """`active=False` no es solo lectura: `TenantMiddleware` cierra todo, lecturas
    incluidas, salvo lo que la cuenta necesita para reactivarse."""

    def test_nothing_of_the_export_flow_passes(self):
        tenant, admin, operator = _team("inactive")
        approved = _approved_request(tenant, operator)

        responses = [
            _client(operator).post(
                REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json"
            ),
            _client(operator).get(CHECK_URL),
            _client(admin).patch(APPROVE_URL.format(pk=approved.pk)),
            _client(operator).post(CONSUME_URL.format(pk=approved.pk)),
        ]

        for resp in responses:
            assert resp.status_code == 403
            assert resp.json()["code"] == "tenant_inactive"
        approved.refresh_from_db()
        assert approved.status == ExportRequest.Status.APPROVED


@pytest.mark.django_db
class TestCancellationTimeline:
    """Durante los 30 días de aviso la cuenta escribe con normalidad; cuando la
    cancelación se aplica queda en solo lectura y conserva la exportación."""

    def test_export_works_before_and_after_the_cancellation_takes_effect(self):
        tenant, admin, _ = _team("active")
        client = _client(admin)

        services.schedule_cancellation(tenant)
        during = client.post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
        assert during.status_code == 201
        assert client.post(ANIMALS_URL, {}, format="json").status_code == 400

        services.apply_cancellation(tenant)
        after = client.post(REQUEST_URL, {"module": "animales", "row_count": 5}, format="json")
        assert after.status_code == 201
        # An admin of Profesional exports without approval: the request is born approved.
        assert after.data["approved"] is True
        assert client.post(CONSUME_URL.format(pk=after.data["id"])).status_code == 200
        assert _is_read_only_refusal(client.post(ANIMALS_URL, {}, format="json"), "cancelled")
