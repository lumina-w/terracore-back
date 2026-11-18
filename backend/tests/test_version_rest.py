"""Un update por REST sube `version` igual que un update por el push de `/sync/`.

`/sync/` marca conflicto cuando la `version` que manda el cliente es menor que
la del servidor. Un PUT/PATCH por REST no la tocaba, así que un cliente offline
con la copia de antes de esa edición la pisaba sin conflicto. Ahora:

- PUT/PATCH de los diez modelos con `SyncFieldsMixin` suben `version` en 1 y la
  respuesta trae la nueva.
- Las acciones REST que editan el stock de un insumo (adjust-stock,
  decrease-stock, borrar o invertir un movimiento) también la suben, y mueven
  `updated_at` para que el pull entregue el cambio.
- El push de `/sync/` la sigue subiendo exactamente en 1.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from animals.serializers import AnimalSerializer
from core.mixins import SyncFieldsMixin, VersionedUpdateMixin
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, Location
from finance.models import (
    Expense,
    LossRecord,
    Payment,
    Purchase,
    PurchaseItem,
    Sale,
    Supplier,
    Worker,
    WorkLog,
)
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance
from production.models import BatchMovement, ProductionBatch

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
MOVEMENTS_URL = "/api/v1/inventory/movements/"


@pytest.fixture
def tenant():
    # Enterprise: pérdidas exigen Enterprise; proveedores, compras y
    # herramientas, Profesional o más.
    return Tenant.objects.create(name="VersionFarm", plan=Tenant.Plan.ENTERPRISE)


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@version.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def operator(tenant):
    return User.objects.create_user(
        email="operador@version.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _tag():
    return uuid.uuid4().hex[:6]


# ── Un registro de cada modelo ──────────────────────────────────────────────


def _animal(tenant):
    return Animal.objects.create(
        tenant=tenant,
        code=f"A-{_tag()}",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )


def _crop(tenant):
    return Crop.objects.create(
        tenant=tenant,
        code=f"C-{_tag()}",
        type="bebidas",
        area_hectares=Decimal("2.50"),
        planting_date=date(2025, 1, 1),
    )


def _facility(tenant):
    return Facility.objects.create(tenant=tenant, name=f"Finca {_tag()}")


def _supply(tenant):
    return Supply.objects.create(
        tenant=tenant, name="Sal", category="alimento", unit="kg", quantity=Decimal("10")
    )


def _tool(tenant):
    return Tool.objects.create(tenant=tenant, name="Pala")


def _tool_maintenance(tenant):
    return ToolMaintenance.objects.create(
        tenant=tenant, tool=_tool(tenant), date=date(2026, 1, 10), cost=Decimal("1000")
    )


def _batch(tenant):
    return ProductionBatch.objects.create(
        tenant=tenant,
        date=date(2026, 1, 10),
        product_type="leche",
        quantity=Decimal("10"),
        unit="L",
    )


def _vaccine(tenant):
    return VaccineRecord.objects.create(
        tenant=tenant,
        animal=_animal(tenant),
        vaccine_name="Aftosa",
        applied_at=timezone.now() - timedelta(days=1),
        expires_at=timezone.localdate() + timedelta(days=300),
    )


def _supplier(tenant):
    return Supplier.objects.create(tenant=tenant, name=f"Agro {_tag()}")


def _purchase(tenant):
    purchase = Purchase.objects.create(
        tenant=tenant, supplier=_supplier(tenant), date=date(2026, 1, 10)
    )
    PurchaseItem.objects.create(
        tenant=tenant,
        purchase=purchase,
        description="Sal",
        quantity=Decimal("2"),
        unit_cost=Decimal("1000"),
        subtotal=Decimal("2000"),
    )
    return purchase


def _loss(tenant):
    return LossRecord.objects.create(
        tenant=tenant, cause="otro", estimated_value=Decimal("1000"), occurred_at=date(2026, 1, 10)
    )


# (url de la colección, fábrica, cuerpo de un PATCH válido)
CASES = {
    "animal": ("/api/v1/animals/", _animal, {"name": "Otra"}),
    "crop": ("/api/v1/crops/", _crop, {"variety": "CCN-51"}),
    "facility": ("/api/v1/facilities/", _facility, {"address": "Vereda El Roble"}),
    "supply": (SUPPLIES_URL, _supply, {"nota": "Bodega 2"}),
    "tool": ("/api/v1/inventory/tools/", _tool, {"notes": "Mango nuevo"}),
    "tool_maintenance": (
        "/api/v1/inventory/tool-maintenances/",
        _tool_maintenance,
        {"notes": "Afilado"},
    ),
    "batch": ("/api/v1/production/batches/", _batch, {"notes": "Ordeño de la mañana"}),
    "vaccine": ("/api/v1/health/vaccines/", _vaccine, {"result": "exitoso"}),
    "supplier": ("/api/v1/finance/suppliers/", _supplier, {"phone": "3001234567"}),
    "purchase": ("/api/v1/finance/purchases/", _purchase, {"notes": "Factura física"}),
    "loss": ("/api/v1/finance/losses/", _loss, {"description": "Granizo"}),
}


# ── PUT / PATCH ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("case", sorted(CASES))
def test_patch_moves_version_one_up_and_returns_it(admin, tenant, case):
    url, factory, body = CASES[case]
    obj = factory(tenant)
    assert obj.version == 1

    resp = _client(admin).patch(f"{url}{obj.pk}/", body, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json()["version"] == 2
    obj.refresh_from_db()
    assert obj.version == 2


@pytest.mark.parametrize("case", sorted(CASES))
def test_put_moves_version_one_up_and_returns_it(admin, tenant, case):
    url, factory, body = CASES[case]
    obj = factory(tenant)
    detail = f"{url}{obj.pk}/"
    current = _client(admin).get(detail).json()
    assert current["version"] == 1

    resp = _client(admin).put(detail, {**current, **body}, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json()["version"] == 2
    obj.refresh_from_db()
    assert obj.version == 2


@pytest.mark.parametrize("case", sorted(CASES))
def test_each_update_counts_and_the_client_cannot_set_version(admin, tenant, case):
    url, factory, body = CASES[case]
    obj = factory(tenant)
    client = _client(admin)

    client.patch(f"{url}{obj.pk}/", body, format="json")
    # `version` es de solo lectura: mandarla no la fija.
    resp = client.patch(f"{url}{obj.pk}/", {**body, "version": 50}, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json()["version"] == 3
    obj.refresh_from_db()
    assert obj.version == 3


def test_a_rejected_update_does_not_move_version(admin, tenant):
    animal = _animal(tenant)
    future = (timezone.localdate() + timedelta(days=5)).isoformat()

    resp = _client(admin).patch(
        f"/api/v1/animals/{animal.pk}/", {"birth_date": future}, format="json"
    )

    assert resp.status_code == 400
    animal.refresh_from_db()
    assert animal.version == 1


def test_the_bump_is_computed_by_the_database_not_from_the_stale_copy(tenant):
    animal = _animal(tenant)
    stale = Animal.objects.get(pk=animal.pk)
    # Otro update se guardó entre la lectura de la vista y su escritura.
    Animal.objects.filter(pk=animal.pk).update(version=5)
    serializer = AnimalSerializer(stale, data={"name": "Tarde"}, partial=True)
    serializer.is_valid(raise_exception=True)

    VersionedUpdateMixin().perform_update(serializer)

    assert serializer.data["version"] == 6
    animal.refresh_from_db()
    assert animal.version == 6


def _routed_viewsets():
    def walk(patterns):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from walk(pattern.url_patterns)
            elif isinstance(pattern, URLPattern):
                cls = getattr(pattern.callback, "cls", None)
                actions = getattr(pattern.callback, "actions", None) or {}
                if cls is not None and {"put", "patch"} & set(actions):
                    yield cls

    return set(walk(get_resolver().url_patterns))


def test_every_routed_update_of_a_synced_model_bumps_version():
    """Un ViewSet nuevo sobre un modelo con `SyncFieldsMixin` que no herede
    `VersionedUpdateMixin` volvería a dejar updates sin subir `version`."""
    covered = set()
    for viewset in _routed_viewsets():
        model = getattr(getattr(viewset, "queryset", None), "model", None)
        if model is None or not issubclass(model, SyncFieldsMixin):
            continue
        assert issubclass(viewset, VersionedUpdateMixin), viewset.__name__
        covered.add(model)

    assert covered == {
        Animal,
        Crop,
        Facility,
        Supply,
        Tool,
        ToolMaintenance,
        ProductionBatch,
        VaccineRecord,
        Supplier,
        Purchase,
        LossRecord,
        Worker,
        Expense,
        WorkLog,
        Sale,
        Payment,
        Location,
        BatchMovement,
    }


# ── Conflictos de /sync/ ────────────────────────────────────────────────────


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _patch(user, url, body):
    resp = _client(user).patch(url, body, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


# (clave de sync, fábrica, url de la colección, campo, valor REST, valor offline)
SYNC_CASES = {
    "animals": (_animal, "/api/v1/animals/", "name", "Online", "Offline"),
    "tools": (_tool, "/api/v1/inventory/tools/", "notes", "online", "offline"),
    "production_batches": (_batch, "/api/v1/production/batches/", "notes", "online", "offline"),
    "vaccine_records": (_vaccine, "/api/v1/health/vaccines/", "result", "exitoso", "reaccion"),
}


@pytest.mark.parametrize("key", sorted(SYNC_CASES))
def test_push_with_the_version_before_a_rest_patch_is_a_conflict(admin, tenant, key):
    factory, url, field, online, offline = SYNC_CASES[key]
    obj = factory(tenant)
    _patch(admin, f"{url}{obj.pk}/", {field: online})

    # El dispositivo offline editó la copia que bajó antes del PATCH (versión 1).
    data = _push(admin, **{key: [{"id": str(obj.pk), field: offline, "version": 1}]})

    assert data["accepted"] == []
    assert [c["id"] for c in data["conflicts"]] == [str(obj.pk)]
    assert data["conflicts"][0][field] == online
    assert data["conflicts"][0]["version"] == 2
    obj.refresh_from_db()
    assert getattr(obj, field) == online
    assert obj.version == 2


@pytest.mark.parametrize("key", sorted(SYNC_CASES))
def test_a_push_on_the_current_version_moves_it_exactly_one(admin, tenant, key):
    factory, url, field, online, offline = SYNC_CASES[key]
    obj = factory(tenant)
    new_version = _patch(admin, f"{url}{obj.pk}/", {field: online})["version"]

    data = _push(admin, **{key: [{"id": str(obj.pk), field: offline, "version": new_version}]})

    assert data["accepted"] == [str(obj.pk)]
    obj.refresh_from_db()
    assert getattr(obj, field) == offline
    assert obj.version == new_version + 1


def _adjust(supply, base, quantity, version):
    """El registro que manda el outbox tras un ajuste de stock offline."""
    return {
        "id": str(supply.pk),
        "name": "Sal",
        "quantity": quantity,
        "quantity_base": base,
        "adjustment_id": str(uuid.uuid4()),
        "version": version,
    }


def test_stale_supply_push_keeps_the_rest_edit_and_still_adds_its_stock(admin, operator, tenant):
    sal = _supply(tenant)
    _patch(admin, f"{SUPPLIES_URL}{sal.pk}/", {"name": "Sal mineralizada"})

    # El operador tenía 10 con versión 1 y sacó 3 sin conexión.
    data = _push(operator, supplies=[_adjust(sal, "10", "7", version=1)])

    assert data["accepted"] == []
    conflict = data["conflicts"][0]
    assert conflict["name"] == "Sal mineralizada"
    assert conflict["quantity"] == "7.000"
    sal.refresh_from_db()
    assert sal.name == "Sal mineralizada"
    assert sal.quantity == Decimal("7")


def test_supply_push_on_the_current_version_moves_it_exactly_one(admin, tenant):
    sal = _supply(tenant)
    version = _patch(admin, f"{SUPPLIES_URL}{sal.pk}/", {"nota": "Bodega 2"})["version"]

    data = _push(admin, supplies=[_adjust(sal, "10", "12", version=version)])

    assert data["accepted"] == [str(sal.pk)]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("12")
    assert sal.version == version + 1


# ── Acciones de stock por REST ──────────────────────────────────────────────


def _backdate(supply):
    """Deja el insumo como si el último pull ya lo hubiera entregado."""
    Supply.objects.filter(pk=supply.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    return timezone.now() - timedelta(minutes=30)


def _pulled(user, since, supply):
    resp = _client(user).get(SYNC_URL, {"last_sync": since.isoformat(), "models": "supplies"})
    assert resp.status_code == 200, resp.content
    return next((row for row in resp.json()["supplies"] if row["id"] == str(supply.pk)), None)


def _movement(tenant, supply, user):
    """Una entrada de 4 ya aplicada al stock (10 -> 14), sin tocar la versión."""
    Supply.objects.filter(pk=supply.pk).update(quantity=Decimal("14"))
    return StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=user,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=Decimal("4"),
        cantidad_anterior=Decimal("10"),
        cantidad_nueva=Decimal("14"),
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )


@pytest.mark.parametrize("tipo,expected", [("entrada", "14.000"), ("salida", "6.000")])
def test_adjust_stock_moves_version_and_reaches_the_pull(admin, tenant, tipo, expected):
    sal = _supply(tenant)
    since = _backdate(sal)

    resp = _client(admin).post(
        f"{SUPPLIES_URL}{sal.pk}/adjust-stock/", {"tipo": tipo, "cantidad": "4"}, format="json"
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["supply"]["version"] == 2
    sal.refresh_from_db()
    assert sal.version == 2
    pulled = _pulled(admin, since, sal)
    assert pulled["version"] == 2
    assert pulled["quantity"] == expected


def test_decrease_stock_moves_version_and_reaches_the_pull(admin, tenant):
    sal = _supply(tenant)
    since = _backdate(sal)

    resp = _client(admin).post(
        f"{SUPPLIES_URL}{sal.pk}/decrease-stock/",
        {"quantity": 3, "reason": "ajuste_manual"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["version"] == 2
    sal.refresh_from_db()
    assert sal.version == 2
    pulled = _pulled(admin, since, sal)
    assert pulled["version"] == 2
    assert pulled["quantity"] == "7.000"


def test_deleting_a_movement_moves_the_supply_version(admin, tenant):
    sal = _supply(tenant)
    movement = _movement(tenant, sal, admin)
    since = _backdate(sal)

    resp = _client(admin).delete(f"{MOVEMENTS_URL}{movement.pk}/")

    assert resp.status_code == 204, resp.content
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")
    assert sal.version == 2
    assert _pulled(admin, since, sal)["version"] == 2


def test_reversing_a_movement_moves_the_supply_version(admin, tenant):
    sal = _supply(tenant)
    movement = _movement(tenant, sal, admin)
    since = _backdate(sal)

    resp = _client(admin).post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")

    assert resp.status_code == 201, resp.content
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")
    assert sal.version == 2
    assert _pulled(admin, since, sal)["version"] == 2


def test_a_refused_stock_action_does_not_move_version(admin, tenant):
    sal = _supply(tenant)

    resp = _client(admin).post(
        f"{SUPPLIES_URL}{sal.pk}/decrease-stock/",
        {"quantity": 50, "reason": "ajuste_manual"},
        format="json",
    )

    assert resp.status_code == 400
    sal.refresh_from_db()
    assert sal.version == 1


def test_an_old_absolute_push_no_longer_undoes_a_rest_stock_move(admin, operator, tenant):
    """Un cliente anterior manda el stock como cantidad absoluta. Con la copia
    de antes de un decrease-stock, antes lo pisaba (volvía a 10); ahora es un
    conflicto y el stock del servidor se conserva."""
    sal = _supply(tenant)
    _client(admin).post(
        f"{SUPPLIES_URL}{sal.pk}/decrease-stock/",
        {"quantity": 3, "reason": "ajuste_manual"},
        format="json",
    )

    data = _push(operator, supplies=[{"id": str(sal.pk), "quantity": "10", "version": 1}])

    assert data["accepted"] == []
    assert [c["quantity"] for c in data["conflicts"]] == ["7.000"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("7")
