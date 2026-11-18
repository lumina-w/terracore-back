"""The Madre column of the animal import: a registered female or a row earlier in the file."""

from datetime import date
from decimal import Decimal

import pytest

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from tests.test_animals import IMPORT_URL, _client

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="Madres")
    user = User.objects.create_user(
        email="admin@madres.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    return tenant, user


def _row(code, **overrides):
    row = {
        "code": code,
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "sex": "hembra",
        "birth_date": "2024-01-10",
        "weight_kg": "300.00",
        "health_status": "sano",
        "location": "Potrero 1",
        "purchase_price": "0",
        "acquired_at": "2024-01-10",
    }
    row.update(overrides)
    return row


def _post(user, records):
    return _client(user).post(IMPORT_URL, {"records": records}, format="json")


def test_links_a_mother_from_an_earlier_row(tenant_admin):
    tenant, user = tenant_admin
    resp = _post(
        user,
        [
            _row("BOV-001"),
            _row(
                "BOV-002", birth_date="2025-02-01", acquired_at="2025-02-01", mother_code="BOV-001"
            ),
        ],
    )
    assert resp.status_code == 201, resp.data["errors"]
    calf = Animal.objects.get(tenant=tenant, code="BOV-002")
    assert calf.mother.code == "BOV-001"


def test_links_a_registered_mother_by_code(tenant_admin):
    tenant, user = tenant_admin
    mother = Animal.objects.create(
        tenant=tenant,
        code="BOV-010",
        name="Lola",
        type="bovino",
        breed="Holstein",
        sex="hembra",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("400"),
        location="Potrero 1",
        purchase_price=Decimal("0"),
    )
    resp = _post(user, [_row("BOV-011", mother_code="BOV-010")])
    assert resp.status_code == 201, resp.data
    assert Animal.objects.get(tenant=tenant, code="BOV-011").mother == mother


@pytest.mark.parametrize(
    "rows, message",
    [
        ([_row("BOV-002", mother_code="BOV-001"), _row("BOV-001")], "ni en una fila anterior"),
        (
            [
                _row("BOV-001", sex="macho"),
                _row(
                    "BOV-002",
                    birth_date="2025-02-01",
                    acquired_at="2025-02-01",
                    mother_code="BOV-001",
                ),
            ],
            "no es hembra",
        ),
        (
            [
                _row("OVI-001", type="ovino", breed="Dorper"),
                _row(
                    "BOV-002",
                    birth_date="2025-02-01",
                    acquired_at="2025-02-01",
                    mother_code="OVI-001",
                ),
            ],
            "mismo tipo",
        ),
        (
            [
                _row("BOV-001"),
                _row(
                    "BOV-002",
                    birth_date="2023-01-01",
                    acquired_at="2023-01-01",
                    mother_code="BOV-001",
                ),
            ],
            "después de su cría",
        ),
    ],
)
def test_refuses_a_mother_from_the_file_that_cannot_be_one(tenant_admin, rows, message):
    tenant, user = tenant_admin
    resp = _post(user, rows)
    assert resp.status_code == 400
    assert any(message in m for e in resp.data["errors"] for m in e["fields"].get("mother", []))
    assert Animal.objects.filter(tenant=tenant).count() == 0


def test_refuses_a_registered_mother_of_another_type(tenant_admin):
    tenant, user = tenant_admin
    Animal.objects.create(
        tenant=tenant,
        code="OVI-010",
        name="Oveja",
        type="ovino",
        breed="Dorper",
        sex="hembra",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("40"),
        location="Potrero 1",
        purchase_price=Decimal("0"),
    )
    resp = _post(user, [_row("BOV-011", mother_code="OVI-010")])
    assert resp.status_code == 400
    assert "mismo tipo" in str(resp.data["errors"])
