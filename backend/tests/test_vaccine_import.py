"""Importación de historiales sanitarios y su plantilla CSV (VaccineRecord)."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from health.views import IMPORT_COLUMNS

IMPORT_URL = "/api/v1/health/vaccines/import/"
TEMPLATE_URL = "/api/v1/health/vaccines/import-template/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FincaSalud")
    admin = User.objects.create_user(
        id=UUID("00000000-0000-0000-0000-000000000001"),
        email="admin@salud.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    return tenant, admin


@pytest.fixture
def animal(tenant_admin):
    tenant, _ = tenant_admin
    return Animal.objects.create(
        tenant=tenant,
        code="ANI-001",
        name="Lucera",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="Establo Norte",
        purchase_price=Decimal("2000000.00"),
    )


def _row(animal_code="ANI-001", **overrides):
    today = date.today()
    row = {
        "animal_code": animal_code,
        "event_type": "vacunacion",
        "vaccine_name": "Aftosa",
        "applied_at": str(today - timedelta(days=30)),
        "expires_at": str(today + timedelta(days=335)),
        "dose": "2",
        "unit": "ml",
        "result": "exitoso",
        "responsible": "00000000-0000-0000-0000-000000000001",
        "hours_worked": "0",
    }
    row.update(overrides)
    return row


# ── Plantilla ─────────────────────────────────────────────────────────────────


def test_template_lists_the_expected_columns(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).get(TEMPLATE_URL)

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    header = response.content.decode().splitlines()[0]
    assert header.split(",") == IMPORT_COLUMNS


def test_template_is_admin_only(tenant_admin):
    tenant, _ = tenant_admin
    operator = User.objects.create_user(
        email="op@salud.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )

    assert _client(operator).get(TEMPLATE_URL).status_code == 403


# ── Import ────────────────────────────────────────────────────────────────────


def test_import_resolves_the_animal_by_code(tenant_admin, animal):
    tenant, admin = tenant_admin

    response = _client(admin).post(IMPORT_URL, {"records": [_row()]}, format="json")

    assert response.status_code == 201
    assert response.data["created"] == 1
    record = VaccineRecord.objects.get(tenant=tenant)
    assert record.animal_id == animal.id
    assert record.vaccine_name == "Aftosa"


def test_import_accepts_several_rows(tenant_admin, animal):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_row(), _row(vaccine_name="Brucelosis")]},
        format="json",
    )

    assert response.status_code == 201
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 2


def test_import_stores_the_treatment_cost(tenant_admin, animal):
    """La plantilla anuncia la columna: el import no puede descartarla."""
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {
            "records": [
                _row(treatment_cost="25000"),
                _row(vaccine_name="Sin costo", treatment_cost="0"),
            ]
        },
        format="json",
    )

    assert response.status_code == 201
    assert VaccineRecord.objects.get(tenant=tenant, vaccine_name="Aftosa").treatment_cost == (
        Decimal("25000")
    )
    assert VaccineRecord.objects.get(tenant=tenant, vaccine_name="Sin costo").treatment_cost == 0


def test_invalid_treatment_cost_is_reported_with_its_row(tenant_admin, animal):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(), _row(treatment_cost="mucho")]}, format="json"
    )

    assert response.status_code == 400
    assert response.data["error_rows"] == [2]
    assert "treatment_cost" in response.data["errors"][0]["fields"]
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 0


def test_unknown_animal_code_fails_the_file(tenant_admin, animal):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_row(), _row(animal_code="NO-EXISTE")]},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error_rows"] == [2]
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 0


def test_animal_of_another_tenant_is_not_resolvable(tenant_admin):
    tenant, admin = tenant_admin
    other = Tenant.objects.create(name="Otra finca")
    Animal.objects.create(
        tenant=other,
        code="ANI-999",
        name="Ajena",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("400.00"),
        location="Establo",
        purchase_price=Decimal("1000000.00"),
    )

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(animal_code="ANI-999")]}, format="json"
    )

    assert response.status_code == 400
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 0


def test_invalid_date_is_reported_with_its_row(tenant_admin, animal):
    _, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(applied_at="14/03/2025")]}, format="json"
    )

    assert response.status_code == 400
    assert response.data["error_rows"] == [1]


def test_future_application_date_is_rejected(tenant_admin, animal):
    _, admin = tenant_admin
    future = date.today() + timedelta(days=10)

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(applied_at=str(future))]}, format="json"
    )

    assert response.status_code == 400


def test_import_refuses_to_move_supply_stock(tenant_admin, animal):
    """El consumo de esos insumos ya ocurrió: descontarlo hoy falsea el inventario."""
    _, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_row(supply_used="algo", quantity_used="2")]},
        format="json",
    )

    assert response.status_code == 400
    assert "supply_used" in response.data["errors"][0]["fields"]


def test_import_is_admin_only(tenant_admin, animal):
    tenant, _ = tenant_admin
    operator = User.objects.create_user(
        email="op-import@salud.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )

    response = _client(operator).post(IMPORT_URL, {"records": [_row()]}, format="json")

    assert response.status_code == 403
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 0


def test_empty_payload_is_a_400(tenant_admin):
    _, admin = tenant_admin

    assert _client(admin).post(IMPORT_URL, {"records": []}, format="json").status_code == 400


def test_import_stores_the_responsible_vet(tenant_admin, animal):
    tenant, admin = tenant_admin
    vet = User.objects.create_user(
        email="vet@salud.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
        position="Veterinario",
    )

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(responsible=str(vet.pk))]}, format="json"
    )

    assert response.status_code == 201
    assert VaccineRecord.objects.get(tenant=tenant).responsible_id == vet.pk


def test_responsible_of_another_tenant_fails_the_file(tenant_admin, animal):
    _, admin = tenant_admin
    other = Tenant.objects.create(name="OtraFinca")
    stranger = User.objects.create_user(
        email="vet@otra.com", password="pass1234", tenant=other, role=User.Role.OPERATOR
    )

    response = _client(admin).post(
        IMPORT_URL, {"records": [_row(responsible=str(stranger.pk))]}, format="json"
    )

    assert response.status_code == 400
    assert "responsible" in response.data["errors"][0]["fields"]
    assert not VaccineRecord.objects.filter(animal=animal).exists()
