"""Regression tests for query-count problems.

A performance fix with no test silently regresses the first time someone adds a
field to a serializer. These assert query counts stay flat as row counts grow,
which is the property that actually matters — the absolute number is incidental.
"""

from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from finance.models import LossRecord
from finance.services import _supplies_cost
from inventory.models import Supply
from production.models import ProductionBatch

pytestmark = pytest.mark.django_db

LOSS_RECORDS_URL = "/api/v1/finance/losses/"


def _enterprise_tenant_admin():
    tenant = Tenant.objects.create(name="PerfTest", plan="enterprise")
    user = User.objects.create_user(
        email="perf_admin@test.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _auth_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


def _loss_records(tenant, user, count):
    for i in range(count):
        LossRecord.objects.create(
            tenant=tenant,
            cause=LossRecord.Cause.MORTALIDAD,
            description=f"perdida {i}",
            estimated_value=1000,
            occurred_at=date.today(),
            recorded_by=user,
        )


class TestLossRecordListQueryCount:
    """LossRecordSerializer exposes recorded_by.full_name.

    Without select_related that is one extra query per row, so the query count
    grows with the number of records instead of staying flat.
    """

    def test_query_count_does_not_grow_with_row_count(self):
        tenant, user = _enterprise_tenant_admin()
        client = _auth_client(user)
        # La primera petición de un usuario sin acceso previo marca `last_login` (una
        # escritura, con tope de 15 min): se calienta fuera de la medición.
        client.get(LOSS_RECORDS_URL)

        _loss_records(tenant, user, 3)
        with CaptureQueriesContext(connection) as few:
            first = client.get(LOSS_RECORDS_URL)

        _loss_records(tenant, user, 17)  # 20 total
        with CaptureQueriesContext(connection) as many:
            second = client.get(LOSS_RECORDS_URL)

        assert first.status_code == 200
        assert second.status_code == 200
        # Same query count for 3 rows and for 20. Before select_related this
        # was baseline + 17.
        assert len(many) == len(few), (
            f"{len(few)} queries for 3 rows vs {len(many)} for 20: N+1 is back"
        )


class TestSuppliesCostQueryCount:
    """_supplies_cost resolved one Supply per JSON item.

    LoteCostViewSet.list calls it once per batch during backfill, so the old
    shape made a single GET cost O(batches x supplies) queries.
    """

    def _batch_with_supplies(self, tenant, n_supplies):
        supplies = [
            Supply.objects.create(
                tenant=tenant,
                name=f"insumo {i}",
                category=Supply.Category.ALIMENTO,
                quantity=100,
                unit="kg",
                unit_cost=10,
            )
            for i in range(n_supplies)
        ]
        return ProductionBatch.objects.create(
            tenant=tenant,
            date=date.today(),
            product_type=ProductionBatch.ProductType.LECHE,
            quantity=10,
            unit="L",
            supplies_used=[{"supply_id": str(s.id), "quantity": 2} for s in supplies],
        )

    def test_resolves_all_supplies_in_one_query(self, django_assert_num_queries):
        tenant, _ = _enterprise_tenant_admin()
        batch = self._batch_with_supplies(tenant, 5)

        with django_assert_num_queries(1):
            total = _supplies_cost(batch)

        # 5 insumos x 2 unidades x 10 de costo unitario
        assert total == 100

    def test_query_count_is_flat_regardless_of_item_count(self, django_assert_num_queries):
        tenant, _ = _enterprise_tenant_admin()
        big_batch = self._batch_with_supplies(tenant, 25)

        with django_assert_num_queries(1):
            _supplies_cost(big_batch)

    def test_no_query_when_no_supply_ids(self, django_assert_num_queries):
        tenant, _ = _enterprise_tenant_admin()
        batch = ProductionBatch.objects.create(
            tenant=tenant,
            date=date.today() - timedelta(days=1),
            product_type=ProductionBatch.ProductType.HUEVOS,
            quantity=1,
            unit="u",
            supplies_used=[{"quantity": 3, "unit_cost": 7}],
        )

        with django_assert_num_queries(0):
            total = _supplies_cost(batch)

        assert total == 21
