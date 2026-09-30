"""Compras y pérdidas: la sede que se escribe tiene que ser una de las permitidas.

La ronda 5 (`test_facility_write_scope.py`) cerró el hueco en animales, cultivos,
lotes, insumos y herramientas: un usuario asignado a la sede A no podía crear un
registro en la B ni mover uno suyo. `finance/purchases` y `finance/losses`
quedaron fuera porque su `facility` seguía validándose solo contra el tenant, así
que un usuario acotado registraba una compra o una pérdida contra otra sede y
movía el gasto de la sede que no ve. Estos tests fijan la misma regla, en el
mismo formato, para esos dos módulos.

Reglas que cubren (las mismas de la ronda 5):

- Una sede fuera de las permitidas es un 400 por campo (`errors.facility`).
- Crear sin sede se admite también a un usuario acotado; queda en el consolidado.
- Editar un registro de una sede que el usuario no ve es un 404: el queryset ya
  lo oculta, así que el serializer ni llega a correr.
- Quien no tiene filas de `UserFacilityPermission` no tiene restricción.
"""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from facilities.services import FACILITY_NOT_PERMITTED_MSG
from finance.models import LossRecord, Purchase, PurchaseItem, Supplier

PURCHASES_URL = "/api/v1/finance/purchases/"
LOSSES_URL = "/api/v1/finance/losses/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _purchase(tenant, code, facility=None):
    supplier = Supplier.objects.filter(tenant=tenant).first()
    purchase = Purchase.objects.create(
        tenant=tenant,
        supplier=supplier,
        facility=facility,
        date=date(2026, 1, 10),
        invoice_number=code,
    )
    PurchaseItem.objects.create(
        tenant=tenant,
        purchase=purchase,
        description="Sal",
        quantity=Decimal("1.00"),
        unit_cost=Decimal("100.00"),
        subtotal=Decimal("100.00"),
    )
    return purchase


def _loss(tenant, code, facility=None):
    return LossRecord.objects.create(
        tenant=tenant,
        facility=facility,
        cause=LossRecord.Cause.MORTALIDAD,
        description=code,
        estimated_value=Decimal("100.00"),
        occurred_at=date(2026, 1, 10),
    )


def _purchase_body(supplier, code, **extra):
    return {
        "supplier": str(supplier.pk),
        "date": "2026-01-10",
        "invoice_number": code,
        "items": [{"description": "Sal", "quantity": "1.00", "unit_cost": "100.00"}],
        **extra,
    }


def _loss_body(supplier, code, **extra):
    # `supplier` no lo usa una pérdida: comparte la firma con `_purchase_body`.
    return {
        "cause": "mortalidad",
        "description": code,
        "estimated_value": "100.00",
        "occurred_at": "2026-01-10",
        **extra,
    }


# Un módulo por fila: URL, cómo armar el POST, cómo crear un registro existente,
# el modelo (para contar y releer) y un campo inocuo que el PATCH puede tocar.
MODULES = {
    "purchases": (PURCHASES_URL, _purchase_body, _purchase, Purchase, {"notes": "Nota nueva"}),
    "losses": (LOSSES_URL, _loss_body, _loss, LossRecord, {"description": "Otra causa"}),
}

module = pytest.mark.parametrize("name", list(MODULES))


@pytest.fixture
def world(db):
    """Tenant Enterprise con dos sedes, un usuario acotado a la A, un admin sin
    filas y otro tenant con su propia sede."""
    tenant = Tenant.objects.create(name="Finca Dos Sedes", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor Único")

    boss = User.objects.create_user(
        email="boss@fin.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@fin.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)

    other = Tenant.objects.create(name="Otra Finca", plan="enterprise")
    alien = Facility.objects.create(tenant=other, name="Sede Ajena")
    return {
        "tenant": tenant,
        "a": a,
        "b": b,
        "boss": boss,
        "scoped": scoped,
        "alien": alien,
        "supplier": supplier,
    }


def _post(world, user, name, facility, code="NUEVO-1"):
    url, body, *_ = MODULES[name]
    extra = {} if facility is None else {"facility": str(facility.id)}
    return _api(user).post(url, body(world["supplier"], code, **extra), format="json")


@pytest.mark.django_db
class TestScopedUserCreates:
    @module
    def test_creates_in_a_permitted_facility(self, world, name):
        resp = _post(world, world["scoped"], name, world["a"])
        assert resp.status_code == 201, resp.data
        assert str(resp.data["facility"]) == str(world["a"].id)

    @module
    def test_cannot_create_in_a_facility_they_lack(self, world, name):
        model = MODULES[name][3]
        resp = _post(world, world["scoped"], name, world["b"])
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        assert model.objects.count() == 0

    @module
    def test_an_admin_scoped_by_rows_is_restricted_like_any_other_user(self, world, name):
        """El recorte no mira el rol, igual que en las lecturas: lo activa tener
        alguna fila de permiso."""
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        assert _post(world, world["boss"], name, world["a"]).status_code == 201
        resp = _post(world, world["boss"], name, world["b"], code="NUEVO-2")
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]

    @module
    def test_a_facility_from_another_tenant_is_still_rejected(self, world, name):
        resp = _post(world, world["scoped"], name, world["alien"])
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]
        # El rechazo es el de tenant, no el de "sede no permitida": no confirma
        # que esa sede exista en otro tenant.
        assert resp.data["errors"]["facility"] != [FACILITY_NOT_PERMITTED_MSG]

    @module
    def test_a_facility_of_another_tenant_is_rejected_for_the_unrestricted_admin_too(
        self, world, name
    ):
        model = MODULES[name][3]
        resp = _post(world, world["boss"], name, world["alien"])
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]
        assert model.objects.count() == 0

    @module
    def test_creating_without_a_facility_is_admitted(self, world, name):
        """Decisión de la ronda 5: sin sede el registro queda en el consolidado.
        No toca datos de otra sede y `/sync/` ya lo admite."""
        model = MODULES[name][3]
        resp = _post(world, world["scoped"], name, None)
        assert resp.status_code == 201, resp.data
        assert resp.data["facility"] is None
        assert model.objects.get().facility_id is None

    @module
    def test_creating_with_a_null_facility_is_admitted(self, world, name):
        url, body, *_ = MODULES[name]
        resp = _api(world["scoped"]).post(
            url, body(world["supplier"], "NUEVO-N", facility=None), format="json"
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["facility"] is None


@pytest.mark.django_db
class TestScopedUserEdits:
    @module
    def test_edits_a_record_of_their_facility(self, world, name):
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(f"{url}{record.pk}/", patch, format="json")
        assert resp.status_code == 200, resp.data

    @module
    def test_resending_the_same_facility_is_fine(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["a"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data

    @module
    def test_cannot_move_their_record_to_a_facility_they_lack(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["b"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["a"].id

    @module
    def test_put_cannot_move_it_either(self, world, name):
        url, body, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).put(
            f"{url}{record.pk}/",
            body(world["supplier"], "EXISTE-1", facility=str(world["b"].id)),
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["a"].id

    @module
    def test_cannot_edit_a_record_of_a_facility_they_lack(self, world, name):
        """El queryset ya lo oculta: 404, y el serializer ni llega a correr."""
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-B", facility=world["b"])
        client = _api(world["scoped"])

        assert client.patch(f"{url}{record.pk}/", patch, format="json").status_code == 404
        assert client.put(f"{url}{record.pk}/", patch, format="json").status_code == 404
        # Ni siquiera trayéndolo a su propia sede.
        move = {"facility": str(world["a"].id)}
        assert client.patch(f"{url}{record.pk}/", move, format="json").status_code == 404
        record.refresh_from_db()
        assert record.facility_id == world["b"].id

    @module
    def test_cannot_edit_a_record_without_facility(self, world, name):
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-S", facility=None)
        resp = _api(world["scoped"]).patch(f"{url}{record.pk}/", patch, format="json")
        assert resp.status_code == 404

    def test_a_purchase_rejected_for_its_facility_keeps_its_items(self, world):
        """El PATCH que trae ítems nuevos y una sede no permitida falla antes de
        tocar nada: los ítems y el total de la compra quedan como estaban."""
        purchase = _purchase(world["tenant"], "F-1", facility=world["a"])
        purchase.total_amount = Decimal("100.00")
        purchase.save(update_fields=["total_amount"])

        resp = _api(world["scoped"]).patch(
            f"{PURCHASES_URL}{purchase.pk}/",
            {
                "facility": str(world["b"].id),
                "items": [{"description": "Otro", "quantity": "5.00", "unit_cost": "10.00"}],
            },
            format="json",
        )

        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        purchase.refresh_from_db()
        assert purchase.facility_id == world["a"].id
        assert purchase.total_amount == Decimal("100.00")
        assert list(purchase.items.values_list("description", flat=True)) == ["Sal"]


@pytest.mark.django_db
class TestUnscopedUserWritesEverywhere:
    """Sin filas de permiso nada cambia: es el caso normal y no debe regresionar."""

    @module
    def test_admin_creates_in_both_facilities(self, world, name):
        assert _post(world, world["boss"], name, world["a"], code="NUEVO-A").status_code == 201
        assert _post(world, world["boss"], name, world["b"], code="NUEVO-B").status_code == 201

    @module
    def test_admin_moves_a_record_between_facilities(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["boss"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["b"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["b"].id

    @module
    def test_a_permission_of_another_user_does_not_restrict_this_one(self, world, name):
        """La restricción es por usuario: las filas de `scoped` no tocan a `boss`."""
        assert UserFacilityPermission.objects.filter(user=world["scoped"]).exists()
        assert _post(world, world["boss"], name, world["b"], code="NUEVO-B").status_code == 201


@pytest.mark.django_db
class TestPermissionOnSeveralFacilities:
    @module
    def test_writes_in_each_assigned_facility_but_not_in_the_rest(self, world, name):
        tenant = world["tenant"]
        c = Facility.objects.create(tenant=tenant, name="Sede C")
        UserFacilityPermission.objects.create(tenant=tenant, user=world["scoped"], facility=c)

        assert _post(world, world["scoped"], name, world["a"], code="NUEVO-A").status_code == 201
        assert _post(world, world["scoped"], name, c, code="NUEVO-C").status_code == 201
        assert _post(world, world["scoped"], name, world["b"], code="NUEVO-B").status_code == 400
