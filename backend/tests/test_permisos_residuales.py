"""Permisos y validaciones residuales (ronda 6, B4).

- `bulk-delete` de lotes y de animales exige Admin, como el DELETE individual, y
  deja una línea de auditoría por registro, escrita solo cuando el borrado de
  todos ya quedó guardado (igual que `bulk-delete` de insumos).
- `bulk_import` de lotes, insumos y herramientas no devuelve el texto de la
  excepción al cliente.
- El PATCH de un movimiento de stock valida `reason` contra `StockReason` y
  exige que `nota` sea un texto.
- "Stock bajo" de las notificaciones usa el criterio `<` de `Supply.is_low_stock`.
- El detalle de una notificación de herramienta respeta el plan del tenant.
"""

import logging
from datetime import date
from decimal import Decimal
from unittest.mock import call, patch

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from inventory.models import StockMovement, Supply, Tool
from inventory.serializers import ToolSerializer
from notifications.middleware import set_current_user
from notifications.models import Notification
from production.models import ProductionBatch
from production.serializers import ProductionBatchSerializer

pytestmark = pytest.mark.django_db

BATCHES_URL = "/api/v1/production/batches/"
BATCHES_BULK_DELETE_URL = f"{BATCHES_URL}bulk-delete/"
BATCHES_IMPORT_URL = f"{BATCHES_URL}import/"
SUPPLIES_IMPORT_URL = "/api/v1/inventory/supplies/import/"
ANIMALS_URL = "/api/v1/animals/"
ANIMALS_BULK_DELETE_URL = f"{ANIMALS_URL}bulk-delete/"
MOVEMENTS_URL = "/api/v1/inventory/movements/"
TOOLS_URL = "/api/v1/inventory/tools/"
TOOLS_IMPORT_URL = f"{TOOLS_URL}import/"
NOTIFICATIONS_URL = "/api/v1/notifications/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _user(tenant, role, tag):
    return User.objects.create_user(
        email=f"{tag}@residuales.co", password="pass1234", tenant=tenant, role=role
    )


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Residuales", plan=Tenant.Plan.PROFESIONAL)


@pytest.fixture
def admin(tenant):
    return _user(tenant, User.Role.ADMIN, "admin")


@pytest.fixture
def operator(tenant):
    return _user(tenant, User.Role.OPERATOR, "operator")


@pytest.fixture
def other_tenant():
    return Tenant.objects.create(name="Otra Finca", plan=Tenant.Plan.PROFESIONAL)


def _batch(tenant, **overrides):
    fields = {
        "tenant": tenant,
        "date": date(2026, 1, 1),
        "product_type": "leche",
        "quantity": Decimal("100.00"),
        "unit": "L",
    }
    fields.update(overrides)
    return ProductionBatch.objects.create(**fields)


def _animal(tenant, code):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("400.00"),
        health_status="sano",
        location="Potrero 1",
        purchase_price=Decimal("1000000"),
    )


def _soft_delete_failing_on_second_call(model):
    """Un `soft_delete` que falla en el segundo registro: el primero ya quedó
    marcado dentro del bloque atómico, que debe deshacerse."""
    original = model.soft_delete
    calls = {"n": 0}

    def flaky(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("fallo simulado")
        return original(self, *args, **kwargs)

    return flaky


# ── 1. bulk-delete de lotes: solo Admin y auditoría ─────────────────────────────


class TestBatchBulkDelete:
    def test_operator_gets_403_like_the_single_delete(self, operator, tenant):
        b1, b2 = _batch(tenant), _batch(tenant)

        bulk = _client(operator).post(
            BATCHES_BULK_DELETE_URL, {"ids": [str(b1.pk), str(b2.pk)]}, format="json"
        )
        single = _client(operator).delete(f"{BATCHES_URL}{b1.pk}/")

        assert bulk.status_code == 403
        assert single.status_code == 403
        assert (
            ProductionBatch.objects.filter(pk__in=[b1.pk, b2.pk], deleted_at__isnull=True).count()
            == 2
        )

    def test_admin_deletes_and_logs_one_audit_line_per_batch(self, admin, tenant):
        b1, b2 = _batch(tenant), _batch(tenant)

        with patch("production.views.log_action") as log:
            resp = _client(admin).post(
                BATCHES_BULK_DELETE_URL, {"ids": [str(b1.pk), str(b2.pk)]}, format="json"
            )

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 2
        assert sorted(log.call_args_list, key=lambda c: str(c.args[3])) == sorted(
            [
                call(admin, "DELETE", "ProductionBatch", b1.pk),
                call(admin, "DELETE", "ProductionBatch", b2.pk),
            ],
            key=lambda c: str(c.args[3]),
        )
        b1.refresh_from_db()
        b2.refresh_from_db()
        assert b1.deleted_at is not None and b2.deleted_at is not None

    def test_another_tenants_batch_is_rejected_and_nothing_is_deleted_or_logged(
        self, admin, tenant, other_tenant
    ):
        mine = _batch(tenant)
        foreign = _batch(other_tenant)

        with patch("production.views.log_action") as log:
            resp = _client(admin).post(
                BATCHES_BULK_DELETE_URL,
                {"ids": [str(mine.pk), str(foreign.pk)]},
                format="json",
            )

        assert resp.status_code == 400
        log.assert_not_called()
        mine.refresh_from_db()
        foreign.refresh_from_db()
        assert mine.deleted_at is None
        assert foreign.deleted_at is None

    def test_a_rollback_leaves_no_audit_line(self, admin, tenant):
        b1, b2 = _batch(tenant), _batch(tenant)

        with (
            patch.object(
                ProductionBatch, "soft_delete", _soft_delete_failing_on_second_call(ProductionBatch)
            ),
            patch("production.views.log_action") as log,
        ):
            resp = _client(admin).post(
                BATCHES_BULK_DELETE_URL, {"ids": [str(b1.pk), str(b2.pk)]}, format="json"
            )

        assert resp.status_code == 500
        log.assert_not_called()
        b1.refresh_from_db()
        b2.refresh_from_db()
        assert b1.deleted_at is None and b2.deleted_at is None


# ── 1. bulk-delete de animales: solo Admin y auditoría ──────────────────────────


class TestAnimalBulkDelete:
    def test_operator_gets_403_like_the_single_delete(self, operator, tenant):
        a1, a2 = _animal(tenant, "R-A1"), _animal(tenant, "R-A2")

        bulk = _client(operator).post(
            ANIMALS_BULK_DELETE_URL, {"ids": [str(a1.pk), str(a2.pk)]}, format="json"
        )
        single = _client(operator).delete(f"{ANIMALS_URL}{a1.pk}/")

        assert bulk.status_code == 403
        assert single.status_code == 403
        assert Animal.objects.filter(pk__in=[a1.pk, a2.pk], deleted_at__isnull=True).count() == 2

    def test_admin_deletes_and_logs_one_audit_line_per_animal(self, admin, tenant):
        a1, a2 = _animal(tenant, "R-B1"), _animal(tenant, "R-B2")

        with patch("animals.views.log_action") as log:
            resp = _client(admin).post(
                ANIMALS_BULK_DELETE_URL, {"ids": [str(a1.pk), str(a2.pk)]}, format="json"
            )

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 2
        assert sorted(log.call_args_list, key=lambda c: str(c.args[3])) == sorted(
            [call(admin, "DELETE", "Animal", a1.pk), call(admin, "DELETE", "Animal", a2.pk)],
            key=lambda c: str(c.args[3]),
        )
        a1.refresh_from_db()
        a2.refresh_from_db()
        assert a1.deleted_at is not None and a2.deleted_at is not None

    def test_another_tenants_animal_is_rejected_and_nothing_is_deleted_or_logged(
        self, admin, tenant, other_tenant
    ):
        mine = _animal(tenant, "R-C1")
        foreign = _animal(other_tenant, "R-C2")

        with patch("animals.views.log_action") as log:
            resp = _client(admin).post(
                ANIMALS_BULK_DELETE_URL,
                {"ids": [str(mine.pk), str(foreign.pk)]},
                format="json",
            )

        assert resp.status_code == 400
        log.assert_not_called()
        mine.refresh_from_db()
        foreign.refresh_from_db()
        assert mine.deleted_at is None
        assert foreign.deleted_at is None

    def test_a_rollback_leaves_no_audit_line(self, admin, tenant):
        a1, a2 = _animal(tenant, "R-D1"), _animal(tenant, "R-D2")

        with (
            patch.object(Animal, "soft_delete", _soft_delete_failing_on_second_call(Animal)),
            patch("animals.views.log_action") as log,
        ):
            resp = _client(admin).post(
                ANIMALS_BULK_DELETE_URL, {"ids": [str(a1.pk), str(a2.pk)]}, format="json"
            )

        assert resp.status_code == 500
        log.assert_not_called()
        a1.refresh_from_db()
        a2.refresh_from_db()
        assert a1.deleted_at is None and a2.deleted_at is None


# ── 2. bulk_import (lotes, insumos, herramientas): sin el texto de la excepción ──

LEAK = "relation prod_internal_table violates constraint zz_secret_idx"


def _assert_row_error_hides_the_exception(resp, caplog):
    assert resp.status_code == 400
    assert resp.data["created"] == 0
    assert [e["row"] for e in resp.data["errors"]] == [1]
    assert LEAK not in resp.content.decode()
    # El detalle sigue en el log del servidor, con su traceback.
    assert any(r.exc_info and LEAK in str(r.exc_info[1]) for r in caplog.records)


class TestBulkImportErrors:
    def test_production_does_not_leak_the_exception_text(self, admin, tenant, caplog):
        record = {"date": "2026-05-03", "product_type": "leche", "quantity": "10", "unit": "L"}

        with (
            patch.object(ProductionBatchSerializer, "save", side_effect=RuntimeError(LEAK)),
            caplog.at_level(logging.ERROR, logger="production.views"),
        ):
            resp = _client(admin).post(BATCHES_IMPORT_URL, {"records": [record]}, format="json")

        _assert_row_error_hides_the_exception(resp, caplog)

    def test_supplies_do_not_leak_the_exception_text(self, admin, tenant, caplog):
        record = {"name": "Sal", "category": "alimento", "quantity": "5", "unit": "kg"}

        with (
            patch("inventory.views.create_supply", side_effect=RuntimeError(LEAK)),
            caplog.at_level(logging.ERROR, logger="inventory.views"),
        ):
            resp = _client(admin).post(SUPPLIES_IMPORT_URL, {"records": [record]}, format="json")

        _assert_row_error_hides_the_exception(resp, caplog)

    def test_tools_do_not_leak_the_exception_text(self, admin, tenant, caplog):
        record = {"name": "Pala", "condition": "bueno"}

        with (
            patch.object(ToolSerializer, "save", side_effect=RuntimeError(LEAK)),
            caplog.at_level(logging.ERROR, logger="inventory.views"),
        ):
            resp = _client(admin).post(TOOLS_IMPORT_URL, {"records": [record]}, format="json")

        _assert_row_error_hides_the_exception(resp, caplog)


# ── 3. PATCH de movimientos: `reason` contra StockReason y `nota` como texto ────


@pytest.fixture
def movement(tenant, admin):
    supply = Supply.objects.create(
        tenant=tenant, name="Sal", category="alimento", quantity=Decimal("50"), unit="kg"
    )
    return StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=admin,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=Decimal("5"),
        cantidad_anterior=Decimal("45"),
        cantidad_nueva=Decimal("50"),
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
        nota="original",
    )


class TestMovementEditValidation:
    @pytest.mark.parametrize("reason", list(StockMovement.StockReason))
    def test_every_stock_reason_is_accepted(self, admin, movement, reason):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"reason": reason.value}, format="json"
        )

        assert resp.status_code == 200, resp.content
        movement.refresh_from_db()
        assert movement.reason == reason.value

    @pytest.mark.parametrize(
        "bad",
        ["Compra", "ajuste manual", "", None, 5, ["Ajuste manual"]],
        ids=["free_text", "wrong_case", "blank", "null", "number", "list"],
    )
    def test_a_reason_outside_stock_reason_is_a_field_error(self, admin, movement, bad):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"reason": bad, "nota": "nueva"}, format="json"
        )

        assert resp.status_code == 400
        assert list(resp.data["errors"]) == ["reason"]
        assert isinstance(resp.data["detail"], str)
        movement.refresh_from_db()
        # Nada se aplica a medias: ni la razón ni la nota que venía con ella.
        assert movement.reason == StockMovement.StockReason.AJUSTE_MANUAL
        assert movement.nota == "original"

    @pytest.mark.parametrize(
        "bad",
        [None, 5, 1.5, True, {"texto": "x"}, ["x"]],
        ids=["null", "integer", "float", "boolean", "object", "list"],
    )
    def test_a_nota_that_is_not_a_string_is_a_field_error(self, admin, movement, bad):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/",
            {"nota": bad, "reason": "Vacuna registrada"},
            format="json",
        )

        assert resp.status_code == 400
        assert list(resp.data["errors"]) == ["nota"]
        assert isinstance(resp.data["detail"], str)
        movement.refresh_from_db()
        # Nada se aplica a medias: ni la nota ni la razón válida que venía con ella.
        assert movement.nota == "original"
        assert movement.reason == StockMovement.StockReason.AJUSTE_MANUAL

    def test_both_field_errors_come_back_together(self, admin, movement):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"reason": "Compra", "nota": None}, format="json"
        )

        assert resp.status_code == 400
        assert sorted(resp.data["errors"]) == ["nota", "reason"]

    @pytest.mark.parametrize("nota", ["corregida", "", "  con espacios  "])
    def test_a_string_nota_is_saved_as_sent_and_can_be_cleared(self, admin, movement, nota):
        resp = _client(admin).patch(f"{MOVEMENTS_URL}{movement.pk}/", {"nota": nota}, format="json")

        assert resp.status_code == 200, resp.content
        movement.refresh_from_db()
        assert movement.nota == nota

    def test_a_missing_nota_leaves_it_untouched(self, admin, movement):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"reason": "Vacuna registrada"}, format="json"
        )

        assert resp.status_code == 200
        movement.refresh_from_db()
        assert movement.nota == "original"
        assert movement.reason == StockMovement.StockReason.VACUNA_REGISTRADA

    def test_a_missing_reason_leaves_it_untouched_and_still_updates_nota(self, admin, movement):
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"nota": "corregida"}, format="json"
        )

        assert resp.status_code == 200
        movement.refresh_from_db()
        assert movement.nota == "corregida"
        assert movement.reason == StockMovement.StockReason.AJUSTE_MANUAL

    def test_the_edit_window_is_checked_before_the_reason(self, operator, movement):
        # El movimiento es del admin: el operario no puede tocarlo, con o sin
        # razón válida. El permiso no se anticipa a la validación.
        resp = _client(operator).patch(
            f"{MOVEMENTS_URL}{movement.pk}/", {"reason": "no vale"}, format="json"
        )

        assert resp.status_code == 403


# ── 4. Un solo criterio de "stock bajo" en las notificaciones ───────────────────


def _edit_supply_as(actor, supply, **fields):
    """Guarda un insumo con `actor` como usuario de la petición, que es lo que
    hace que las señales de notificaciones se disparen."""
    for name, value in fields.items():
        setattr(supply, name, value)
    set_current_user(actor)
    try:
        supply.save()
    finally:
        set_current_user(None)


def _supply(tenant, quantity, minimum):
    return Supply.objects.create(
        tenant=tenant,
        name="Concentrado",
        category="alimento",
        quantity=Decimal(quantity),
        min_quantity=Decimal(minimum),
        unit="kg",
    )


class TestStockLowSignalBoundaries:
    @pytest.mark.parametrize(
        "quantity,minimum,fires",
        [
            ("10", "10", False),
            ("9.99", "10", True),
            ("11", "10", False),
            ("0", "0", False),
            ("0", "5", True),
        ],
        ids=["at_minimum", "below", "above", "zero_minimum_zero_stock", "empty_with_minimum"],
    )
    def test_fires_only_below_the_minimum(self, tenant, admin, operator, quantity, minimum, fires):
        supply = _supply(tenant, "100", minimum)

        _edit_supply_as(operator, supply, quantity=Decimal(quantity))

        types = set(
            Notification.objects.filter(tenant=tenant, recipient=admin).values_list(
                "type", flat=True
            )
        )
        assert (Notification.Type.STOCK_LOW in types) is fires
        # Cuando no dispara, el cambio sigue avisando como una edición normal.
        assert (Notification.Type.SUPPLY_UPDATED in types) is (not fires)

    def test_a_supply_already_at_zero_with_zero_minimum_stays_quiet_on_any_edit(
        self, tenant, admin, operator
    ):
        supply = _supply(tenant, "0", "0")

        _edit_supply_as(operator, supply, name="Concentrado renombrado")

        assert not Notification.objects.filter(
            tenant=tenant, type=Notification.Type.STOCK_LOW
        ).exists()

    def test_the_signal_agrees_with_is_low_stock(self, tenant, admin, operator):
        supply = _supply(tenant, "100", "10")

        _edit_supply_as(operator, supply, quantity=Decimal("10"))
        supply.refresh_from_db()

        assert supply.is_low_stock is False
        assert not Notification.objects.filter(
            tenant=tenant, type=Notification.Type.STOCK_LOW
        ).exists()


# ── 5. Detalle de una notificación de herramienta: plan del tenant ──────────────


def _plan_world(plan):
    tenant = Tenant.objects.create(name=f"Finca {plan}", plan=plan)
    owner = _user(tenant, User.Role.ADMIN, f"owner-{plan}")
    tool = Tool.objects.create(tenant=tenant, name="Guadaña", code="G-1", notes="afilar cada mes")
    return tenant, owner, tool


def _tool_notification(tenant, recipient, tool, **overrides):
    fields = {
        "tenant": tenant,
        "recipient": recipient,
        "type": Notification.Type.TOOL_UPDATED,
        "message": "actualizó la herramienta",
        # Formato escaso de las notificaciones viejas: el detalle lo completa
        # leyendo la herramienta viva.
        "metadata": {"model": "tool", "id": str(tool.id)},
    }
    fields.update(overrides)
    return Notification.objects.create(**fields)


class TestToolNotificationDetailByPlan:
    def test_semilla_gets_the_same_403_as_the_tools_module(self):
        tenant, owner, tool = _plan_world(Tenant.Plan.SEMILLA)
        n = _tool_notification(tenant, owner, tool)
        client = _client(owner)

        detail = client.get(f"{NOTIFICATIONS_URL}{n.id}/")
        module = client.get(TOOLS_URL)

        assert detail.status_code == module.status_code == 403
        assert detail.data == module.data
        assert detail.data["code"] == "module_not_available"
        assert detail.data["current_plan"] == "semilla"
        assert detail.data["required_plan"] == "profesional"
        # Ni el estado vivo de la herramienta ni sus notas salen en la respuesta.
        assert "Guadaña" not in detail.content.decode()
        assert "afilar" not in detail.content.decode()

    @pytest.mark.parametrize("plan", [Tenant.Plan.PROFESIONAL, Tenant.Plan.ENTERPRISE])
    def test_plans_with_tools_get_the_enriched_detail(self, plan):
        tenant, owner, tool = _plan_world(plan)
        n = _tool_notification(tenant, owner, tool)

        resp = _client(owner).get(f"{NOTIFICATIONS_URL}{n.id}/")

        assert resp.status_code == 200
        assert resp.data["metadata"]["nombre"] == "Guadaña"
        assert resp.data["metadata"]["notas"] == "afilar cada mes"

    @pytest.mark.parametrize("plan", list(Tenant.Plan))
    def test_the_detail_opens_exactly_when_the_tools_module_does(self, plan):
        tenant, owner, tool = _plan_world(plan)
        n = _tool_notification(tenant, owner, tool)
        client = _client(owner)

        assert (
            client.get(f"{NOTIFICATIONS_URL}{n.id}/").status_code
            == client.get(TOOLS_URL).status_code
        )

    @pytest.mark.parametrize(
        "overrides",
        [
            {"type": Notification.Type.TOOL_CREATED, "metadata": {}},
            {"type": Notification.Type.TOOL_DELETED, "metadata": {}},
            # Tipo viejo que el enum ya no tiene: solo la metadata delata la herramienta.
            {"type": "herramienta_created"},
        ],
        ids=["type_created", "type_deleted", "legacy_type_by_metadata"],
    )
    def test_every_way_of_being_a_tool_notification_is_gated(self, overrides):
        tenant, owner, tool = _plan_world(Tenant.Plan.SEMILLA)
        n = _tool_notification(tenant, owner, tool, **overrides)

        resp = _client(owner).get(f"{NOTIFICATIONS_URL}{n.id}/")

        assert resp.status_code == 403

    def test_notifications_of_other_modules_do_not_depend_on_the_plan(self):
        tenant, owner, tool = _plan_world(Tenant.Plan.SEMILLA)
        supply = Supply.objects.create(
            tenant=tenant, name="Maíz", category="alimento", quantity=Decimal("5"), unit="kg"
        )
        n = Notification.objects.create(
            tenant=tenant,
            recipient=owner,
            type=Notification.Type.SUPPLY_UPDATED,
            message="insumo",
            metadata={"model": "supply", "id": str(supply.id)},
        )

        resp = _client(owner).get(f"{NOTIFICATIONS_URL}{n.id}/")

        assert resp.status_code == 200
        assert resp.data["metadata"]["nombre"] == "Maíz"

    def test_a_downgraded_tenant_can_still_mark_read_and_delete_its_tool_notification(self):
        tenant, owner, tool = _plan_world(Tenant.Plan.SEMILLA)
        n = _tool_notification(tenant, owner, tool)
        client = _client(owner)

        marked = client.patch(f"{NOTIFICATIONS_URL}{n.id}/")
        removed = client.delete(f"{NOTIFICATIONS_URL}{n.id}/")

        assert marked.status_code == 200
        assert removed.status_code == 204
        assert not Notification.objects.filter(pk=n.id).exists()

    def test_the_gate_answers_404_before_403_for_someone_elses_notification(self):
        tenant, owner, tool = _plan_world(Tenant.Plan.SEMILLA)
        teammate = _user(tenant, User.Role.OPERATOR, "teammate")
        n = _tool_notification(tenant, teammate, tool)

        resp = _client(owner).get(f"{NOTIFICATIONS_URL}{n.id}/")

        assert resp.status_code == 404
