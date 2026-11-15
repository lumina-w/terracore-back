"""Production module: auth, tenant isolation, batch_code generation, CRUD, filters."""

import uuid

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Supply
from production.models import ProductionBatch

BATCHES_URL = "/api/v1/production/batches/"
BULK_DELETE_URL = "/api/v1/production/batches/bulk-delete/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _batch_payload(**overrides):
    payload = {
        "date": "2026-05-03",
        "product_type": "leche",
        "quantity": "100.00",
        "unit": "L",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def tenant_user(db):
    tenant = Tenant.objects.create(name="FarmA")
    user = User.objects.create_user(
        email="admin@farma.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


@pytest.fixture
def other_tenant_user(db):
    tenant = Tenant.objects.create(name="FarmB")
    user = User.objects.create_user(
        email="admin@farmb.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


# ── Authentication ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAuthentication:
    def test_unauthenticated_returns_401(self):
        assert APIClient().get(BATCHES_URL).status_code == 401

    def test_unauthenticated_post_returns_401(self):
        assert APIClient().post(BATCHES_URL, _batch_payload(), format="json").status_code == 401


# ── batch_code auto-generation ─────────────────────────────────────────────────


@pytest.mark.django_db
class TestBatchCode:
    def test_auto_generated_on_create(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BATCHES_URL, _batch_payload(), format="json")
        assert resp.status_code == 201
        assert resp.data["batch_code"] != ""

    def test_format_prefix_date_sequence(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(
            BATCHES_URL, _batch_payload(product_type="leche", date="2026-05-03"), format="json"
        )
        assert resp.data["batch_code"] == "LEC-001"

    def test_sequential_increments_per_day_and_type(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        r1 = c.post(
            BATCHES_URL, _batch_payload(product_type="carne", date="2026-05-03"), format="json"
        )
        r2 = c.post(
            BATCHES_URL, _batch_payload(product_type="carne", date="2026-05-03"), format="json"
        )
        assert r1.data["batch_code"] == "CAR-001"
        assert r2.data["batch_code"] == "CAR-002"

    def test_the_sequence_runs_per_type_across_days(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        r1 = c.post(
            BATCHES_URL, _batch_payload(product_type="leche", date="2026-05-01"), format="json"
        )
        r2 = c.post(
            BATCHES_URL, _batch_payload(product_type="leche", date="2026-05-02"), format="json"
        )
        r3 = c.post(
            BATCHES_URL, _batch_payload(product_type="huevos", date="2026-05-02"), format="json"
        )
        assert r1.data["batch_code"] == "LEC-001"
        assert r2.data["batch_code"] == "LEC-002"
        assert r3.data["batch_code"] == "HUE-001"

    def test_old_codes_are_kept_and_skipped(self, tenant_user):
        tenant, user = tenant_user
        ProductionBatch.objects.create(
            tenant=tenant,
            batch_code="LCH-2026-05-03-001",
            date="2026-05-03",
            product_type="leche",
            quantity="1",
            unit="L",
        )
        resp = _client(user).post(
            BATCHES_URL, _batch_payload(product_type="leche", date="2026-05-04"), format="json"
        )
        assert resp.data["batch_code"] == "LEC-001"

    @pytest.mark.parametrize(
        "product_type,prefix",
        [
            ("leche", "LEC"),
            ("carnes", "CAR"),
            ("huevos", "HUE"),
            ("apicolas", "API"),
            ("fibras", "FIB"),
            ("cereales", "CER"),
            ("cafe_cacao", "CAF"),
            ("otro", "OTR"),
            # Old types an offline client may still push.
            ("huevo", "HUE"),
            ("miel", "API"),
        ],
    )
    def test_prefix_per_product_type(self, tenant_user, product_type, prefix):
        _, user = tenant_user
        resp = _client(user).post(
            BATCHES_URL,
            _batch_payload(product_type=product_type, date="2026-01-01"),
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["batch_code"].startswith(f"{prefix}-")

    def test_batch_code_field_is_readonly(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["batch_code"] = "CUSTOM-IGNORED"
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["batch_code"] != "CUSTOM-IGNORED"


# ── Tenant isolation ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestTenantIsolation:
    def test_list_excludes_other_tenant_batches(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        _client(user_a).post(BATCHES_URL, _batch_payload(), format="json")
        resp = _client(user_b).get(BATCHES_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 0

    def test_retrieve_other_tenant_batch_returns_404(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        create = _client(user_a).post(BATCHES_URL, _batch_payload(), format="json")
        resp = _client(user_b).get(f"{BATCHES_URL}{create.data['id']}/")
        assert resp.status_code == 404


# ── CRUD ───────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestCRUD:
    def test_create_returns_201(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BATCHES_URL, _batch_payload(), format="json")
        assert resp.status_code == 201
        assert "id" in resp.data

    def test_list_returns_own_batches(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        c.post(BATCHES_URL, _batch_payload(date="2026-05-01"), format="json")
        c.post(BATCHES_URL, _batch_payload(date="2026-05-02"), format="json")
        resp = c.get(BATCHES_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 2

    def test_retrieve_returns_200(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        create = c.post(BATCHES_URL, _batch_payload(), format="json")
        resp = c.get(f"{BATCHES_URL}{create.data['id']}/")
        assert resp.status_code == 200
        assert resp.data["id"] == create.data["id"]

    def test_partial_update_quantity(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        create = c.post(BATCHES_URL, _batch_payload(), format="json")
        resp = c.patch(f"{BATCHES_URL}{create.data['id']}/", {"quantity": "250.00"}, format="json")
        assert resp.status_code == 200
        assert resp.data["quantity"] == "250.000"

    def test_delete_returns_204(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        create = c.post(BATCHES_URL, _batch_payload(), format="json")
        resp = c.delete(f"{BATCHES_URL}{create.data['id']}/")
        assert resp.status_code == 204


# ── Filters ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFilters:
    def test_filter_by_product_type(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        c.post(BATCHES_URL, _batch_payload(product_type="leche", date="2026-05-01"), format="json")
        c.post(BATCHES_URL, _batch_payload(product_type="carne", date="2026-05-02"), format="json")
        resp = c.get(BATCHES_URL, {"product_type": "leche"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["product_type"] == "leche"

    def test_filter_by_date_range(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        c.post(BATCHES_URL, _batch_payload(date="2026-01-10"), format="json")
        c.post(BATCHES_URL, _batch_payload(date="2026-03-15"), format="json")
        c.post(BATCHES_URL, _batch_payload(date="2026-06-01"), format="json")
        resp = c.get(BATCHES_URL, {"date__gte": "2026-02-01", "date__lte": "2026-05-01"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["date"] == "2026-03-15"

    def test_invalid_product_type_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).get(BATCHES_URL, {"product_type": "naranja"})
        assert resp.status_code == 400

    def test_invalid_date_format_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).get(BATCHES_URL, {"date__gte": "03-05-2026"})
        assert resp.status_code == 400


# ── Serializer validation ──────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSuppliesUsedValidation:
    def test_missing_name_returns_400(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [{"quantity": 10, "unit": "kg"}]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400

    def test_quantity_zero_returns_400(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [{"name": "Pasto", "quantity": 0, "unit": "kg"}]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400

    def test_not_a_list_returns_400(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = {"name": "Pasto", "quantity": 10, "unit": "kg"}
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400

    def test_valid_supplies_used_accepted(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [{"name": "Pasto", "quantity": 50, "unit": "kg"}]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 201

    def test_invalid_supply_id_uuid_returns_400(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Pasto", "quantity": 10, "unit": "kg", "supply_id": "not-a-uuid"}
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400


# ── Supply stock decrease ──────────────────────────────────────────────────────


def _make_supply(tenant, name, qty, category="alimento"):
    return Supply.objects.create(
        tenant=tenant,
        name=name,
        category=category,
        quantity=qty,
        min_quantity=0,
        unit="kg",
    )


@pytest.mark.django_db
class TestBatchSupplyDecrease:
    def test_batch_with_supply_ids_decreases_all_stocks(self, tenant_user):
        tenant, user = tenant_user
        s1 = _make_supply(tenant, "Concentrado", 100)
        s2 = _make_supply(tenant, "Agua", 50)
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Concentrado", "quantity": 12, "unit": "kg", "supply_id": str(s1.id)},
            {"name": "Agua", "quantity": 5, "unit": "L", "supply_id": str(s2.id)},
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 201
        s1.refresh_from_db()
        s2.refresh_from_db()
        assert float(s1.quantity) == 88.0
        assert float(s2.quantity) == 45.0
        assert "insumos_descuentos" in resp.data
        assert len(resp.data["insumos_descuentos"]) == 2

    def test_batch_one_insufficient_stock_rejects_all(self, tenant_user):
        tenant, user = tenant_user
        s1 = _make_supply(tenant, "Concentrado", 100)
        s2 = _make_supply(tenant, "Agua", 3)
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Concentrado", "quantity": 12, "unit": "kg", "supply_id": str(s1.id)},
            {"name": "Agua", "quantity": 5, "unit": "L", "supply_id": str(s2.id)},
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400
        s1.refresh_from_db()
        s2.refresh_from_db()
        assert float(s1.quantity) == 100.0
        assert float(s2.quantity) == 3.0
        assert ProductionBatch.objects.count() == 0
        assert "insufficient_supplies" in resp.data

    def test_batch_atomic_rollback_preserves_all_stocks(self, tenant_user):
        tenant, user = tenant_user
        s1 = _make_supply(tenant, "Concentrado", 100)
        s2 = _make_supply(tenant, "Agua", 1)
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Concentrado", "quantity": 10, "unit": "kg", "supply_id": str(s1.id)},
            {"name": "Agua", "quantity": 5, "unit": "L", "supply_id": str(s2.id)},
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400
        s1.refresh_from_db()
        assert float(s1.quantity) == 100.0
        assert ProductionBatch.objects.count() == 0

    def test_batch_without_supply_ids_works_as_before(self, tenant_user):
        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [{"name": "Pasto", "quantity": 50, "unit": "kg"}]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 201
        assert "insumos_descuentos" not in resp.data

    def test_batch_nonexistent_supply_id_returns_400(self, tenant_user):
        import uuid

        _, user = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Ghost", "quantity": 1, "unit": "kg", "supply_id": str(uuid.uuid4())}
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400

    def test_batch_supply_from_other_tenant_returns_400(self, tenant_user, other_tenant_user):
        tenant_b, _ = other_tenant_user
        supply = _make_supply(tenant_b, "Foraneo", 100)
        _, user_a = tenant_user
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Foraneo", "quantity": 10, "unit": "kg", "supply_id": str(supply.id)}
        ]
        resp = _client(user_a).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 400
        supply.refresh_from_db()
        assert float(supply.quantity) == 100.0
        assert ProductionBatch.objects.count() == 0

    def test_batch_mixed_with_and_without_supply_id(self, tenant_user):
        tenant, user = tenant_user
        s1 = _make_supply(tenant, "Concentrado", 50)
        payload = _batch_payload()
        payload["supplies_used"] = [
            {"name": "Concentrado", "quantity": 10, "unit": "kg", "supply_id": str(s1.id)},
            {"name": "Pasto", "quantity": 20, "unit": "kg"},
        ]
        resp = _client(user).post(BATCHES_URL, payload, format="json")
        assert resp.status_code == 201
        s1.refresh_from_db()
        assert float(s1.quantity) == 40.0
        assert len(resp.data["insumos_descuentos"]) == 1

    def test_import_drops_supply_id_so_deleting_never_returns_unconsumed_stock(self, tenant_user):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Concentrado", 50)
        c = _client(user)
        resp = c.post(
            f"{BATCHES_URL}import/",
            {
                "records": [
                    _batch_payload(
                        supplies_used=[
                            {
                                "name": "Concentrado",
                                "quantity": 12,
                                "unit": "kg",
                                "supply_id": str(supply.id),
                            }
                        ]
                    )
                ]
            },
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["created"] == 1
        batch = ProductionBatch.objects.get(tenant=tenant)
        assert batch.supplies_used == [{"name": "Concentrado", "quantity": 12, "unit": "kg"}]
        supply.refresh_from_db()
        assert float(supply.quantity) == 50.0

        # Deleting or editing the imported batch later must not return stock that never left.
        del_resp = c.delete(f"{BATCHES_URL}{batch.id}/")
        assert del_resp.status_code == 204
        supply.refresh_from_db()
        assert float(supply.quantity) == 50.0


# ── Bulk Delete ────────────────────────────────────────────────────────────────


def _create_batch(client, **overrides):
    resp = client.post(BATCHES_URL, _batch_payload(**overrides), format="json")
    assert resp.status_code == 201
    return resp.data["id"]


@pytest.mark.django_db
class TestBulkDelete:

    # ── Auth ───────────────────────────────────────────────────────────────────

    def test_unauthenticated_returns_401(self):
        resp = APIClient().post(BULK_DELETE_URL, {"ids": []}, format="json")
        assert resp.status_code == 401

    # ── Happy path ─────────────────────────────────────────────────────────────

    def test_delete_single_batch_returns_200(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        batch_id = _create_batch(c)
        resp = c.post(BULK_DELETE_URL, {"ids": [batch_id]}, format="json")
        assert resp.status_code == 200

    def test_delete_single_batch_returns_correct_count(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        batch_id = _create_batch(c)
        resp = c.post(BULK_DELETE_URL, {"ids": [batch_id]}, format="json")
        assert resp.data["deleted_count"] == 1

    def test_delete_multiple_batches_returns_correct_count(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        ids = [_create_batch(c, date=f"2026-0{i}-01") for i in range(1, 4)]
        resp = c.post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 3

    def test_response_message_format(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        ids = [_create_batch(c, date=f"2026-0{i}-01") for i in range(1, 3)]
        resp = c.post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.data["message"] == "2 lote(s) eliminado(s) exitosamente."

    def test_response_has_required_keys(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        batch_id = _create_batch(c)
        resp = c.post(BULK_DELETE_URL, {"ids": [batch_id]}, format="json")
        assert "deleted_count" in resp.data
        assert "message" in resp.data

    def test_batches_removed_from_db(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        ids = [_create_batch(c, date=f"2026-0{i}-01") for i in range(1, 4)]
        c.post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert ProductionBatch.objects.filter(deleted_at__isnull=False).count() == 3
        assert ProductionBatch.objects.filter(deleted_at__isnull=True).count() == 0

    def test_only_targeted_batches_deleted(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        b1 = _create_batch(c, date="2026-01-01")
        _create_batch(c, date="2026-02-01")
        c.post(BULK_DELETE_URL, {"ids": [b1]}, format="json")
        assert ProductionBatch.objects.filter(deleted_at__isnull=True).count() == 1
        assert ProductionBatch.objects.filter(deleted_at__isnull=False).count() == 1

    # ── Atomicity — missing IDs ────────────────────────────────────────────────

    def test_one_nonexistent_id_returns_400(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        batch_id = _create_batch(c)
        resp = c.post(BULK_DELETE_URL, {"ids": [batch_id, str(uuid.uuid4())]}, format="json")
        assert resp.status_code == 400

    def test_one_nonexistent_id_preserves_all_batches(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        batch_id = _create_batch(c)
        c.post(BULK_DELETE_URL, {"ids": [batch_id, str(uuid.uuid4())]}, format="json")
        assert ProductionBatch.objects.count() == 1

    def test_all_nonexistent_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(
            BULK_DELETE_URL,
            {"ids": [str(uuid.uuid4()), str(uuid.uuid4())]},
            format="json",
        )
        assert resp.status_code == 400

    def test_atomic_rollback_on_missing_preserves_all(self, tenant_user):
        _, user = tenant_user
        c = _client(user)
        b1 = _create_batch(c, date="2026-01-01")
        b2 = _create_batch(c, date="2026-02-01")
        c.post(BULK_DELETE_URL, {"ids": [b1, b2, str(uuid.uuid4())]}, format="json")
        assert ProductionBatch.objects.count() == 2

    # ── Atomicity — cross-tenant IDs ──────────────────────────────────────────

    def test_foreign_tenant_id_mixed_with_own_returns_400(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        c_a, c_b = _client(user_a), _client(user_b)
        own_id = _create_batch(c_a)
        foreign_id = _create_batch(c_b)
        resp = c_a.post(BULK_DELETE_URL, {"ids": [own_id, foreign_id]}, format="json")
        assert resp.status_code == 400

    def test_foreign_tenant_id_mixed_preserves_all_batches(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        c_a, c_b = _client(user_a), _client(user_b)
        own_id = _create_batch(c_a)
        _create_batch(c_b)
        c_a.post(BULK_DELETE_URL, {"ids": [own_id, str(uuid.uuid4())]}, format="json")
        assert ProductionBatch.objects.count() == 2

    def test_only_foreign_tenant_id_returns_400(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        foreign_id = _create_batch(_client(user_b))
        resp = _client(user_a).post(BULK_DELETE_URL, {"ids": [foreign_id]}, format="json")
        assert resp.status_code == 400

    def test_only_foreign_tenant_id_batch_not_deleted(self, tenant_user, other_tenant_user):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        foreign_id = _create_batch(_client(user_b))
        _client(user_a).post(BULK_DELETE_URL, {"ids": [foreign_id]}, format="json")
        assert ProductionBatch.objects.count() == 1

    # ── Input validation ──────────────────────────────────────────────────────

    def test_empty_ids_list_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BULK_DELETE_URL, {"ids": []}, format="json")
        assert resp.status_code == 400

    def test_ids_not_a_list_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BULK_DELETE_URL, {"ids": "not-a-list"}, format="json")
        assert resp.status_code == 400

    def test_ids_as_dict_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BULK_DELETE_URL, {"ids": {"key": "val"}}, format="json")
        assert resp.status_code == 400

    def test_missing_ids_key_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BULK_DELETE_URL, {}, format="json")
        assert resp.status_code == 400

    def test_empty_body_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).post(BULK_DELETE_URL, format="json")
        assert resp.status_code == 400

    # ── Role-based access ─────────────────────────────────────────────────────

    def test_operator_cannot_bulk_delete(self, db):
        # Solo Admin, igual que el DELETE individual.
        tenant = Tenant.objects.create(name="FarmOp")
        admin = User.objects.create_user(
            email="admin@farmop.com", password="pass", tenant=tenant, role=User.Role.ADMIN
        )
        operator = User.objects.create_user(
            email="op@farmop.com", password="pass", tenant=tenant, role=User.Role.OPERATOR
        )
        batch_id = _create_batch(_client(admin))
        resp = _client(operator).post(BULK_DELETE_URL, {"ids": [batch_id]}, format="json")
        assert resp.status_code == 403
        assert ProductionBatch.objects.get(pk=batch_id).deleted_at is None

    def test_readonly_user_cannot_bulk_delete(self, db):
        tenant = Tenant.objects.create(name="FarmRO")
        admin = User.objects.create_user(
            email="admin@farmro.com", password="pass", tenant=tenant, role=User.Role.ADMIN
        )
        readonly = User.objects.create_user(
            email="ro@farmro.com", password="pass", tenant=tenant, role=User.Role.READONLY
        )
        batch_id = _create_batch(_client(admin))
        resp = _client(readonly).post(BULK_DELETE_URL, {"ids": [batch_id]}, format="json")
        assert resp.status_code == 403
