from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility
from finance.models import Supplier, Worker
from finance.serializers import LossRecordSerializer, PurchaseSerializer, SaleSerializer
from inventory.models import Supply
from production.models import ProductionBatch


def context():
    return {"request": SimpleNamespace(tenant=SimpleNamespace(id=1), user=SimpleNamespace())}


def resource(facility_id):
    return SimpleNamespace(tenant_id=1, facility_id=facility_id)


@pytest.mark.parametrize(
    ("serializer", "data"),
    [
        (
            PurchaseSerializer,
            {"facility": SimpleNamespace(pk=1), "items": [{"supply": resource(2)}]},
        ),
        (LossRecordSerializer, {"facility": SimpleNamespace(pk=1), "supply": resource(2)}),
        (SaleSerializer, {"facility": SimpleNamespace(pk=1), "batch": resource(2)}),
    ],
)
def test_cross_facility_reference_is_rejected(serializer, data):
    with patch("finance.serializers.ensure_facility_permitted"):
        with pytest.raises(ValidationError):
            serializer(context=context()).validate(data)


@pytest.fixture
def finance_world(db):
    tenant = Tenant.objects.create(name="Farm", plan="enterprise")
    other = Tenant.objects.create(name="Other", plan="enterprise")
    facilities = [
        Facility.objects.create(tenant=t, name=n)
        for t, n in ((tenant, "A"), (tenant, "B"), (other, "C"))
    ]
    user = User.objects.create_user(
        email="security@example.com", password="pass1234", tenant=tenant, role="admin"
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    supplies = [
        Supply.objects.create(
            tenant=f.tenant, facility=f, name="Feed", category="alimento", unit="kg"
        )
        for f in facilities
    ]
    batches = [
        ProductionBatch.objects.create(
            tenant=f.tenant,
            facility=f,
            date="2026-01-01",
            product_type="leche",
            quantity=Decimal("100"),
            unit="L",
            responsible=user if f.tenant_id == tenant.pk else None,
            hours_worked=2,
        )
        for f in facilities
    ]
    supplier = Supplier.objects.create(tenant=tenant, name="Supplier")
    # Every account already has its single worker profile (finance.signals).
    worker = Worker.objects.get(user=user)
    worker.facility = facilities[0]
    worker.save(update_fields=["facility"])
    return client, facilities, supplies, batches, supplier, worker


@pytest.mark.django_db
@pytest.mark.parametrize(
    "resource", ["purchase", "sale", "loss", "loss-batch", "expense", "work-log"]
)
@pytest.mark.parametrize("index,expected", [(0, 201), (1, 400), (2, 400)])
def test_financial_reference_scope(finance_world, resource, index, expected):
    client, facilities, supplies, batches, supplier, worker = finance_world
    common = {"facility": str(facilities[0].pk), "date": "2026-01-02"}
    bodies = {
        "purchase": (
            "purchases",
            {
                **common,
                "supplier": str(supplier.pk),
                "invoice_number": "1",
                "status": "recibida",
                "items": [{"supply": str(supplies[index].pk), "quantity": "1", "unit_cost": "1"}],
            },
        ),
        "sale": (
            "sales",
            {
                **common,
                "batch": str(batches[index].pk),
                "product": "Milk",
                "quantity": "1",
                "unit_price": "1",
            },
        ),
        "loss": (
            "losses",
            {
                "facility": common["facility"],
                "occurred_at": common["date"],
                "cause": "mortalidad",
                "quantity": "1",
                "estimated_value": "1",
                "supply": str(supplies[index].pk),
            },
        ),
        "loss-batch": (
            "losses",
            {
                "facility": common["facility"],
                "occurred_at": common["date"],
                "cause": "mortalidad",
                "quantity": "1",
                "estimated_value": "1",
                "batch": str(batches[index].pk),
            },
        ),
        "expense": (
            "expenses",
            {
                **common,
                "category": "general",
                "description": "Expense",
                "amount": "1",
                "batch": str(batches[index].pk),
            },
        ),
        "work-log": (
            "work-logs",
            {
                **common,
                "worker": str(worker.pk),
                "hours": "1",
                "activity": "Work",
                "batch": str(batches[index].pk),
            },
        ),
    }
    path, body = bodies[resource]
    response = client.post(f"/api/v1/finance/{path}/", body, format="json")
    assert response.status_code == expected, response.data
    if resource == "purchase":
        supplies[index].refresh_from_db()
        assert supplies[index].quantity == (1 if index == 0 else 0)


@pytest.mark.django_db
def test_supplier_is_tenant_scoped(finance_world):
    client, facilities, supplies, _, supplier, _ = finance_world
    alien = Supplier.objects.create(tenant=facilities[2].tenant, name="Other supplier")
    body = {
        "facility": str(facilities[0].pk),
        "date": "2026-01-02",
        "invoice_number": "2",
        "items": [{"supply": str(supplies[0].pk), "quantity": "1", "unit_cost": "1"}],
    }
    response = client.post(
        "/api/v1/finance/purchases/", {**body, "supplier": str(alien.pk)}, format="json"
    )
    assert response.status_code == 400
    response = client.post(
        "/api/v1/finance/purchases/", {**body, "supplier": str(supplier.pk)}, format="json"
    )
    assert response.status_code == 201, response.data
    expense = {
        "facility": body["facility"],
        "date": body["date"],
        "category": "general",
        "description": "Expense",
        "amount": "1",
    }
    assert (
        client.post(
            "/api/v1/finance/expenses/", {**expense, "supplier": str(alien.pk)}, format="json"
        ).status_code
        == 400
    )
    response = client.post(
        "/api/v1/finance/expenses/", {**expense, "supplier": str(supplier.pk)}, format="json"
    )
    assert response.status_code == 201, response.data


@pytest.mark.django_db
def test_loss_animal_and_financial_health_links(finance_world):
    from django.utils import timezone

    from animals.models import Animal
    from health.models import VaccineRecord

    client, facilities, _, _, _, worker = finance_world
    animals = [
        Animal.objects.create(
            tenant=f.tenant,
            facility=f,
            code=f"A{i}",
            name="Cow",
            type="bovino",
            breed="Cow",
            birth_date="2020-01-01",
            weight_kg=100,
            purchase_price=0,
        )
        for i, f in enumerate(facilities)
    ]
    events = [
        VaccineRecord.objects.create(
            tenant=f.tenant, facility=f, animal=animal, applied_at=timezone.now()
        )
        for f, animal in zip(facilities, animals, strict=True)
    ]
    facility = str(facilities[0].pk)
    for index, expected in ((0, 201), (1, 400), (2, 400)):
        loss = {
            "facility": facility,
            "occurred_at": "2026-01-02",
            "cause": "mortalidad",
            "quantity": "1",
            "estimated_value": "1",
            "animal": str(animals[index].pk),
        }
        expense = {
            "facility": facility,
            "date": "2026-01-02",
            "category": "general",
            "description": "Test",
            "amount": "1",
            "health_events": [str(events[index].pk)],
        }
        work = {
            "facility": facility,
            "date": "2026-01-02",
            "worker": str(worker.pk),
            "hours": "1",
            "activity": "Test",
            "health_event": str(events[index].pk),
        }
        for path, payload in (("losses", loss), ("expenses", expense), ("work-logs", work)):
            response = client.post(f"/api/v1/finance/{path}/", payload, format="json")
            assert response.status_code == expected, (path, index, response.data)


@pytest.mark.django_db
def test_ledger_rejects_existing_cross_facility_purchase(finance_world):
    from finance.ledger import receive_purchase
    from finance.models import Purchase, PurchaseItem

    _, facilities, supplies, _, supplier, _ = finance_world
    purchase = Purchase.objects.create(
        tenant=facilities[0].tenant,
        facility=facilities[0],
        supplier=supplier,
        date="2026-01-02",
        status="recibida",
    )
    PurchaseItem.objects.create(
        tenant=purchase.tenant, purchase=purchase, supply=supplies[1], quantity=1, unit_cost=1
    )
    with pytest.raises(ValidationError):
        receive_purchase(purchase, None)
    supplies[1].refresh_from_db()
    assert supplies[1].quantity == 0


@pytest.mark.django_db
def test_sync_purchase_rejects_supply_from_another_facility(finance_world):
    from uuid import uuid4

    client, facilities, supplies, _, supplier, _ = finance_world

    def record(supply):
        return {
            "id": str(uuid4()),
            "facility": str(facilities[0].pk),
            "supplier": str(supplier.pk),
            "date": "2026-01-02",
            "invoice_number": str(uuid4()),
            "status": "recibida",
            "items": [
                {"id": str(uuid4()), "supply": str(supply.pk), "quantity": "1", "unit_cost": "1"}
            ],
        }

    wrong = record(supplies[1])
    response = client.post("/api/v1/sync/", {"purchases": [wrong]}, format="json")
    assert response.status_code == 200
    assert response.data["rejected"] and not response.data["accepted"]
    supplies[1].refresh_from_db()
    assert supplies[1].quantity == 0
    own = record(supplies[0])
    response = client.post("/api/v1/sync/", {"purchases": [own]}, format="json")
    assert response.status_code == 200
    assert own["id"] in response.data["accepted"], response.data


def _worker_in(facility, user):
    worker = Worker.objects.get(user=user)
    worker.facility = facility
    worker.save(update_fields=["facility"])
    return worker


@pytest.mark.django_db
def test_worker_links_follow_facility_and_tenant(finance_world):
    client, facilities, _, _, _, worker = finance_world
    workers = [
        worker,
        _worker_in(
            facilities[1],
            User.objects.create_user(
                email="other-worker@example.com",
                password="pass1234",
                tenant=facilities[1].tenant,
                role=User.Role.OPERATOR,
            ),
        ),
        Worker.objects.create(tenant=facilities[2].tenant, facility=facilities[2], name="Alien"),
    ]
    for index, expected in ((0, 201), (1, 400), (2, 400)):
        common = {
            "facility": str(facilities[0].pk),
            "date": "2026-01-02",
            "worker": str(workers[index].pk),
        }
        expense = {**common, "category": "general", "description": "Expense", "amount": "1"}
        work = {**common, "hours": "1", "activity": "Work"}
        for path, payload in (("expenses", expense), ("work-logs", work)):
            response = client.post(f"/api/v1/finance/{path}/", payload, format="json")
            assert response.status_code == expected, (path, index, response.data)


@pytest.mark.django_db
def test_scoped_user_cannot_reference_other_facility_tools_or_batches(finance_world):
    from facilities.models import UserFacilityPermission
    from inventory.models import Tool

    _, facilities, _, batches, _, _ = finance_world
    user = User.objects.create_user(
        email="operator-scope@example.com",
        password="pass1234",
        tenant=facilities[0].tenant,
        role=User.Role.OPERATOR,
    )
    UserFacilityPermission.objects.create(tenant=user.tenant, user=user, facility=facilities[0])
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    tools = [Tool.objects.create(tenant=f.tenant, facility=f, name="Tool") for f in facilities]
    for index, expected in ((0, 201), (1, 400), (2, 400)):
        maintenance = {"tool": str(tools[index].pk), "date": "2026-01-02", "cost": "1"}
        movement = {
            "batch": str(batches[index].pk),
            "kind": "salida",
            "reason": "perdida",
            "quantity": "1",
            "date": "2026-01-02",
        }
        for path, body in (
            ("inventory/tool-maintenances", maintenance),
            ("production/movements", movement),
        ):
            response = client.post(f"/api/v1/{path}/", body, format="json")
            assert response.status_code == expected, (path, index, response.data)


@pytest.mark.django_db
def test_health_event_also_requires_access_to_current_animal_facility(finance_world):
    from django.utils import timezone

    from animals.models import Animal
    from facilities.models import UserFacilityPermission
    from health.models import VaccineRecord

    _, facilities, _, _, _, _ = finance_world
    user = User.objects.create_user(
        email="event-scope@example.com",
        password="pass1234",
        tenant=facilities[0].tenant,
        role=User.Role.OPERATOR,
    )
    UserFacilityPermission.objects.create(tenant=user.tenant, user=user, facility=facilities[0])
    animal = Animal.objects.create(
        tenant=user.tenant,
        facility=facilities[1],
        code="MOVED",
        name="Cow",
        type="bovino",
        breed="Cow",
        birth_date="2020-01-01",
        weight_kg=100,
        purchase_price=0,
    )
    event = VaccineRecord.objects.create(
        tenant=user.tenant, facility=facilities[0], animal=animal, applied_at=timezone.now()
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    body = {
        "facility": str(facilities[0].pk),
        "date": "2026-01-02",
        "category": "general",
        "description": "Test",
        "amount": "1",
        "health_events": [str(event.pk)],
    }
    response = client.post("/api/v1/finance/expenses/", body, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_scoped_user_cannot_pay_unassigned_record(finance_world):
    from facilities.models import UserFacilityPermission
    from finance.models import Sale

    _, facilities, _, batches, _, _ = finance_world
    user = User.objects.create_user(
        email="payment-scope@example.com",
        password="pass1234",
        tenant=facilities[0].tenant,
        role=User.Role.OPERATOR,
    )
    UserFacilityPermission.objects.create(tenant=user.tenant, user=user, facility=facilities[0])
    sale = Sale.objects.create(
        tenant=user.tenant,
        facility=None,
        batch=batches[0],
        date="2026-01-02",
        product="Milk",
        quantity=1,
        unit_price=1,
        total=1,
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    response = client.post(
        "/api/v1/finance/payments/",
        {"sale": str(sale.pk), "date": "2026-01-02", "amount": "1", "method": "efectivo"},
        format="json",
    )
    assert response.status_code == 400, response.data


@pytest.mark.django_db
def test_financial_updates_cannot_change_facility_or_references_across_facilities(finance_world):
    client, facilities, supplies, batches, supplier, _ = finance_world
    base = {"facility": str(facilities[0].pk), "date": "2026-01-02"}
    purchase = {
        **base,
        "supplier": str(supplier.pk),
        "invoice_number": "UPD",
        "items": [{"supply": str(supplies[0].pk), "quantity": "1", "unit_cost": "1"}],
    }
    sale = {
        **base,
        "batch": str(batches[0].pk),
        "product": "Milk",
        "quantity": "1",
        "unit_price": "1",
    }
    for path, body, changes in (
        (
            "purchases",
            purchase,
            {"items": [{"supply": str(supplies[1].pk), "quantity": "1", "unit_cost": "1"}]},
        ),
        ("sales", sale, {"batch": str(batches[1].pk)}),
    ):
        created = client.post(f"/api/v1/finance/{path}/", body, format="json")
        assert created.status_code == 201, created.data
        url = f"/api/v1/finance/{path}/{created.data['id']}/"
        for change in (changes, {"facility": str(facilities[1].pk)}):
            response = client.patch(url, change, format="json")
            assert response.status_code == 400, response.data
        assert client.patch(url, {"notes": "Updated"}, format="json").status_code == 200


@pytest.mark.django_db
def test_purchase_reception_failure_rolls_back_create(finance_world):
    from finance.models import Purchase

    client, facilities, supplies, _, supplier, _ = finance_world
    body = {
        "facility": str(facilities[0].pk),
        "supplier": str(supplier.pk),
        "date": "2026-01-02",
        "invoice_number": "ROLLBACK",
        "status": "recibida",
        "items": [{"supply": str(supplies[0].pk), "quantity": "1", "unit_cost": "1"}],
    }
    with patch(
        "finance.ledger.receive_purchase", side_effect=ValidationError({"items": "No permitido."})
    ):
        response = client.post("/api/v1/finance/purchases/", body, format="json")
    assert response.status_code == 400
    assert not Purchase.objects.filter(invoice_number="ROLLBACK").exists()


@pytest.mark.django_db
def test_sync_sale_rejects_batch_from_another_facility(finance_world):
    from uuid import uuid4

    client, facilities, _, batches, _, _ = finance_world

    def record(batch):
        return {
            "id": str(uuid4()),
            "facility": str(facilities[0].pk),
            "batch": str(batch.pk),
            "date": "2026-01-02",
            "product": "Milk",
            "quantity": "1",
            "unit_price": "1",
        }

    wrong = record(batches[1])
    response = client.post("/api/v1/sync/", {"sales": [wrong]}, format="json")
    assert response.status_code == 200
    assert response.data["rejected"] and not response.data["accepted"]
    own = record(batches[0])
    response = client.post("/api/v1/sync/", {"sales": [own]}, format="json")
    assert response.status_code == 200
    assert own["id"] in response.data["accepted"], response.data


@pytest.mark.django_db
def test_restricted_operator_financial_references(finance_world):
    from facilities.models import UserFacilityPermission

    _, facilities, supplies, batches, supplier, _ = finance_world
    user = User.objects.create_user(
        email="finance-restricted@example.com",
        password="pass1234",
        tenant=facilities[0].tenant,
        role=User.Role.OPERATOR,
    )
    UserFacilityPermission.objects.create(tenant=user.tenant, user=user, facility=facilities[0])
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    for index, expected in ((0, 201), (1, 400), (2, 400)):
        common = {"facility": str(facilities[0].pk), "date": "2026-01-02"}
        purchase = {
            **common,
            "supplier": str(supplier.pk),
            "invoice_number": f"OP-{index}",
            "items": [{"supply": str(supplies[index].pk), "quantity": "1", "unit_cost": "1"}],
        }
        sale = {
            **common,
            "batch": str(batches[index].pk),
            "product": "Milk",
            "quantity": "1",
            "unit_price": "1",
        }
        for path, body in (("purchases", purchase), ("sales", sale)):
            response = client.post(f"/api/v1/finance/{path}/", body, format="json")
            assert response.status_code == expected, (path, index, response.data)
