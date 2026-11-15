"""Supply-specific tests: new fields, extended filters, bulk-delete, decrease-stock."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Supply
from notifications.models import Notification

SUPPLIES_URL = "/api/v1/inventory/supplies/"
BULK_DELETE_URL = f"{SUPPLIES_URL}bulk-delete/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmX")
    user = User.objects.create_user(
        email="admin@farmx.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _make_supply(tenant, **kwargs):
    defaults = dict(name="Pasto", category="alimento", quantity=100, min_quantity=20, unit="kg")
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, **defaults)


# ── Create with all fields ─────────────────────────────────────────────────────


@pytest.mark.django_db
class TestCreateSupply:
    def test_create_supply_all_fields(self, tenant_admin):
        _, user = tenant_admin
        payload = {
            "name": "Concentrado Lechero",
            "category": "alimento",
            "quantity": "340.00",
            "min_quantity": "200.00",
            "unit": "kg",
            "supplier": "Agroveterinaria Urabá",
            "last_purchase": "2026-05-20",
            "unit_cost": "45000.00",
            "nota": "Proveedor confiable",
        }
        resp = _client(user).post(SUPPLIES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["unit_cost"] == "45000.00"
        assert resp.data["nota"] == "Proveedor confiable"
        assert resp.data["last_purchase"] == "2026-05-20"

    def test_create_negative_quantity_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            SUPPLIES_URL,
            {"name": "X", "category": "alimento", "quantity": "-1", "unit": "kg"},
            format="json",
        )
        assert resp.status_code == 400

    def test_create_negative_unit_cost_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            SUPPLIES_URL,
            {
                "name": "X",
                "category": "alimento",
                "quantity": "10",
                "unit": "kg",
                "unit_cost": "-5",
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_supply_name_is_unique_per_facility_among_live_rows(self, tenant_admin):
        from facilities.models import Facility

        tenant, user = tenant_admin
        f1 = Facility.objects.create(tenant=tenant, name="Sede Norte")
        f2 = Facility.objects.create(tenant=tenant, name="Sede Sur")
        c = _client(user)

        r1 = c.post(
            SUPPLIES_URL,
            {
                "name": "Sal Mineralizada",
                "category": "suplementos",
                "quantity": "10",
                "unit": "kg",
                "facility": str(f1.pk),
            },
            format="json",
        )
        assert r1.status_code == 201

        # Case- and accent-insensitive repeat in the same facility is refused.
        dup = c.post(
            SUPPLIES_URL,
            {
                "name": "  sal   mineralízada ",
                "category": "suplementos",
                "quantity": "5",
                "unit": "kg",
                "facility": str(f1.pk),
            },
            format="json",
        )
        assert dup.status_code == 400
        assert "name" in dup.data["errors"]

        # Same name in another facility of the tenant is allowed.
        other_fac = c.post(
            SUPPLIES_URL,
            {
                "name": "Sal Mineralizada",
                "category": "suplementos",
                "quantity": "5",
                "unit": "kg",
                "facility": str(f2.pk),
            },
            format="json",
        )
        assert other_fac.status_code == 201

        # After soft-deleting the row in f1, its name can be reused in f1.
        assert c.delete(f"{SUPPLIES_URL}{r1.data['id']}/").status_code == 204
        reused = c.post(
            SUPPLIES_URL,
            {
                "name": "Sal Mineralizada",
                "category": "suplementos",
                "quantity": "8",
                "unit": "kg",
                "facility": str(f1.pk),
            },
            format="json",
        )
        assert reused.status_code == 201


# ── Filters ───────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSupplyFilters:
    def test_filter_by_nombre(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Concentrado Bovino")
        _make_supply(tenant, name="Pasto Kikuyo")
        resp = _client(user).get(SUPPLIES_URL, {"name": "Concentrado"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Concentrado Bovino"

    def test_filter_by_categoria(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="A", category="alimento")
        _make_supply(tenant, name="B", category="medicamento")
        resp = _client(user).get(SUPPLIES_URL, {"category": "alimento"})
        assert resp.status_code == 200
        assert all(s["category"] == "alimento" for s in resp.data)
        assert len(resp.data) == 1

    def test_filter_by_estado_ok(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        _make_supply(tenant, name="Bajo", quantity=10, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"status": "ok"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "OK"

    def test_filter_by_estado_bajo(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Bajo", quantity=10, min_quantity=20)
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        _make_supply(tenant, name="Critico", quantity=0, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"status": "bajo"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Bajo"

    def test_filter_by_estado_critico(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Critico", quantity=0, min_quantity=20)
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"status": "critico"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Critico"

    def test_filter_by_price_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Cheap", unit_cost=1000)
        _make_supply(tenant, name="Expensive", unit_cost=50000)
        resp = _client(user).get(SUPPLIES_URL, {"cost_min": "2000", "cost_max": "60000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Expensive"

    def test_filter_by_date_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Recent", last_purchase="2026-05-01")
        _make_supply(tenant, name="Old", last_purchase="2025-01-01")
        resp = _client(user).get(
            SUPPLIES_URL,
            {
                "last_purchase_after": "2026-01-01",
                "last_purchase_before": "2026-12-31",
            },
        )
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Recent"

    def test_filter_by_proveedor(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="A", supplier="Agroveterinaria Urabá")
        _make_supply(tenant, name="B", supplier="Otro Proveedor")
        resp = _client(user).get(SUPPLIES_URL, {"supplier": "Agroveter"})
        assert resp.status_code == 200
        assert len(resp.data) == 1

    def test_filter_by_cantidad_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Small", quantity=5)
        _make_supply(tenant, name="Big", quantity=500)
        resp = _client(user).get(SUPPLIES_URL, {"quantity_min": "100", "quantity_max": "600"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Big"


# ── Bulk delete ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestBulkDelete:
    def test_bulk_delete_success(self, tenant_admin):
        tenant, user = tenant_admin
        s1 = _make_supply(tenant, name="S1")
        s2 = _make_supply(tenant, name="S2")
        s3 = _make_supply(tenant, name="S3")
        ids = [str(s1.pk), str(s2.pk), str(s3.pk)]
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 3
        # bulk_delete does soft-delete: rows remain but are excluded from active queries
        assert not Supply.objects.filter(pk__in=ids, deleted_at__isnull=True).exists()

    def test_bulk_delete_atomic_rejects_all_on_invalid_id(self, tenant_admin):
        tenant, user = tenant_admin
        s1 = _make_supply(tenant, name="S1")
        s2 = _make_supply(tenant, name="S2")
        fake_id = "00000000-0000-0000-0000-000000000000"
        ids = [str(s1.pk), str(s2.pk), fake_id]
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 400
        assert Supply.objects.filter(pk__in=[s1.pk, s2.pk]).count() == 2

    def test_bulk_delete_empty_ids_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(BULK_DELETE_URL, {"ids": []}, format="json")
        assert resp.status_code == 400

    def test_bulk_delete_other_tenant_supply_returns_400(self, tenant_admin, db):
        tenant_a, user_a = tenant_admin
        tenant_b = Tenant.objects.create(name="FarmB2")
        supply_b = _make_supply(tenant_b, name="BSupply")
        resp = _client(user_a).post(BULK_DELETE_URL, {"ids": [str(supply_b.pk)]}, format="json")
        assert resp.status_code == 400
        assert Supply.objects.filter(pk=supply_b.pk).exists()


# ── Decrease stock ────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDecreaseStock:
    def test_decrease_stock_success(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="Vacuna", quantity=340, min_quantity=50)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(
            url, {"quantity": 10, "reason": "vacuna_registrada"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["cantidad_anterior"] == 340.0
        assert resp.data["cantidad_nueva"] == 330.0
        assert resp.data["quantity_decreased"] == 10.0
        supply.refresh_from_db()
        assert float(supply.quantity) == 330.0

    def test_decrease_stock_maps_reason_token_to_stockreason(self, tenant_admin):
        from inventory.models import StockMovement

        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="Jeringa", quantity=100, min_quantity=10)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(
            url, {"quantity": 5, "reason": "vacuna_registrada"}, format="json"
        )
        assert resp.status_code == 200
        movement = StockMovement.objects.get(supply=supply, tipo="salida")
        assert movement.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        # the free-text token is no longer duplicated into `nota`
        assert movement.nota == ""

    def test_decrease_stock_insufficient_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="Escaso", quantity=5, min_quantity=10)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 400
        supply.refresh_from_db()
        assert float(supply.quantity) == 5.0

    def test_decrease_stock_invalid_reason_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=100)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 5, "reason": "razon_invalida"}, format="json")
        assert resp.status_code == 400

    def test_decrease_stock_zero_quantity_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=100)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 0, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 400

    def test_decrease_stock_notifies_other_admins_when_low(self, tenant_admin):
        tenant, user = tenant_admin
        # Second recipient in the tenant, who gets the unread copy.
        other_admin = User.objects.create_user(
            email="admin2@farmx.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        supply = _make_supply(tenant, name="BajoSupply", quantity=30, min_quantity=25)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 200
        # quantity now 20 <= min_quantity 25 → post_save signal notifies other admins
        assert Notification.objects.filter(
            tenant=tenant,
            recipient=other_admin,
            type=Notification.Type.STOCK_LOW,
        ).exists()
        # the actor keeps their own copy in the activity feed, unread until opened
        own = Notification.objects.get(
            tenant=tenant, recipient=user, type=Notification.Type.STOCK_LOW
        )
        assert own.read is False

    def test_decrease_stock_no_notification_when_still_ok(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="OKSupply", quantity=200, min_quantity=20)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 200
        assert not Notification.objects.filter(
            tenant=tenant,
            type=Notification.Type.STOCK_LOW,
        ).exists()


# ── Edit window: StockMovement ────────────────────────────────────────────────

MOVEMENTS_URL = "/api/v1/inventory/movements/"


def _make_operator(tenant, email="op@farmx.com"):
    return User.objects.create_user(
        email=email,
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )


@pytest.fixture
def farm_with_movement(db):
    from decimal import Decimal

    from inventory.models import StockMovement

    tenant = Tenant.objects.create(name="FarmMov")
    admin = User.objects.create_user(
        email="admin@farmmov.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="op@farmmov.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    supply = Supply.objects.create(
        tenant=tenant,
        name="Sal Mineralizada",
        category="suplementos",
        quantity=Decimal("100"),
        min_quantity=Decimal("10"),
        unit="kg",
    )
    # Registered by the operator: an operator can only correct their own
    # movements, so the window tests below need one of theirs.
    movement = StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=operator,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=Decimal("50"),
        cantidad_anterior=Decimal("50"),
        cantidad_nueva=Decimal("100"),
        reason="ajuste_manual",
    )
    return tenant, admin, operator, supply, movement


@pytest.mark.django_db
def test_operator_can_patch_movement_within_window(farm_with_movement):
    _, _, operator, _, movement = farm_with_movement
    resp = _client(operator).patch(
        f"{MOVEMENTS_URL}{movement.id}/", {"nota": "Corrección"}, format="json"
    )
    assert resp.status_code == 200
    movement.refresh_from_db()
    assert movement.nota == "Corrección"


@pytest.mark.django_db
def test_operator_cannot_patch_movement_after_window(farm_with_movement):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, _, operator, _, movement = farm_with_movement
    future = timezone.now() + timedelta(minutes=11)
    with mock_patch("inventory.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(operator).patch(
            f"{MOVEMENTS_URL}{movement.id}/", {"nota": "Tarde"}, format="json"
        )
    assert resp.status_code == 403
    assert "Ventana de edición cerrada" in str(resp.data)


@pytest.mark.django_db
def test_admin_can_patch_movement_anytime(farm_with_movement):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, admin, _, _, movement = farm_with_movement
    future = timezone.now() + timedelta(hours=2)
    with mock_patch("inventory.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(admin).patch(
            f"{MOVEMENTS_URL}{movement.id}/", {"nota": "Admin sin límite"}, format="json"
        )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_operator_can_delete_movement_within_window(farm_with_movement):
    _, _, operator, supply, movement = farm_with_movement
    cantidad_antes = supply.quantity
    resp = _client(operator).delete(f"{MOVEMENTS_URL}{movement.id}/")
    assert resp.status_code == 204
    supply.refresh_from_db()
    assert supply.quantity == cantidad_antes - movement.cantidad


@pytest.mark.django_db
def test_operator_cannot_delete_movement_after_window(farm_with_movement):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, _, operator, _, movement = farm_with_movement
    future = timezone.now() + timedelta(minutes=11)
    with mock_patch("inventory.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(operator).delete(f"{MOVEMENTS_URL}{movement.id}/")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_admin_can_delete_movement_anytime(farm_with_movement):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, admin, _, supply, movement = farm_with_movement
    future = timezone.now() + timedelta(hours=5)
    with mock_patch("inventory.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(admin).delete(f"{MOVEMENTS_URL}{movement.id}/")
    assert resp.status_code == 204


# ── Edit window: RegistroVacunacion ───────────────────────────────────────────

REGISTROS_URL = "/api/v1/salud-animal/vacunaciones/"

# The edit window still exists on RegistroVacunacionViewSet, but the route that
# reached it was unregistered along with the rest of the deprecated subsystem, so
# these five can only 404 now. Same deal as backend/tests/test_salud_animal.py:
# skipped rather than deleted, so re-registering the route restores the coverage.
deprecated_route = pytest.mark.skip(
    reason="Deprecated subsystem: the salud-animal routes are no longer registered."
)


@pytest.fixture
def farm_with_registro(db):
    from datetime import date
    from decimal import Decimal

    from animals.models import Animal
    from health.models import RegistroVacunacion, Vacuna

    tenant = Tenant.objects.create(name="FarmReg")
    admin = User.objects.create_user(
        email="admin@farmreg.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="op@farmreg.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    vacuna = Vacuna.objects.create(tenant=tenant, nombre="Aftosa Test")
    animal = Animal.objects.create(
        tenant=tenant,
        code="R001",
        name="RegAnimal",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("400"),
        location="potrero",
        purchase_price=Decimal("2000000"),
    )
    registro = RegistroVacunacion.objects.create(
        tenant=tenant,
        animal=animal,
        vacuna=vacuna,
        fecha_aplicacion=date(2026, 5, 27),
    )
    return tenant, admin, operator, registro


@deprecated_route
@pytest.mark.django_db
def test_operator_can_patch_registro_within_window(farm_with_registro):
    _, _, operator, registro = farm_with_registro
    resp = _client(operator).patch(
        f"{REGISTROS_URL}{registro.id}/", {"observaciones": "Actualizado"}, format="json"
    )
    assert resp.status_code == 200


@deprecated_route
@pytest.mark.django_db
def test_operator_cannot_patch_registro_after_window(farm_with_registro):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, _, operator, registro = farm_with_registro
    future = timezone.now() + timedelta(minutes=11)
    with mock_patch("health.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(operator).patch(
            f"{REGISTROS_URL}{registro.id}/", {"observaciones": "Tarde"}, format="json"
        )
    assert resp.status_code == 403
    assert "Ventana de edición cerrada" in str(resp.data)


@deprecated_route
@pytest.mark.django_db
def test_admin_can_patch_registro_anytime(farm_with_registro):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, admin, _, registro = farm_with_registro
    future = timezone.now() + timedelta(hours=3)
    with mock_patch("health.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(admin).patch(
            f"{REGISTROS_URL}{registro.id}/", {"observaciones": "Admin OK"}, format="json"
        )
    assert resp.status_code == 200


@deprecated_route
@pytest.mark.django_db
def test_operator_can_delete_registro_within_window(farm_with_registro):
    _, _, operator, registro = farm_with_registro
    resp = _client(operator).delete(f"{REGISTROS_URL}{registro.id}/")
    assert resp.status_code == 204


@deprecated_route
@pytest.mark.django_db
def test_operator_cannot_delete_registro_after_window(farm_with_registro):
    from datetime import timedelta
    from unittest.mock import patch as mock_patch

    from django.utils import timezone

    _, _, operator, registro = farm_with_registro
    future = timezone.now() + timedelta(minutes=11)
    with mock_patch("health.views.timezone") as mock_tz:
        mock_tz.now.return_value = future
        resp = _client(operator).delete(f"{REGISTROS_URL}{registro.id}/")
    assert resp.status_code == 403
