from io import BytesIO
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from core.spreadsheet import MAX_IMPORT_COLUMNS, read_xlsx_records
from notifications.models import Notification


@pytest.fixture
def api(db):
    tenant = Tenant.objects.create(name="Limits", plan="enterprise")
    user = User.objects.create_user(
        email="limits@example.com", password="pass1234", tenant=tenant, role="admin"
    )
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client, tenant, user


@pytest.mark.django_db
def test_notification_list_has_bounded_pages(api):
    client, tenant, user = api
    Notification.objects.bulk_create(
        [
            Notification(
                tenant=tenant, recipient=user, type=Notification.Type.ANIMAL_CREATED, message=str(i)
            )
            for i in range(510)
        ]
    )
    for query in ("", "?global=true"):
        response = client.get("/api/v1/notifications/" + query)
        assert response.status_code == 200
        assert len(response.data["notifications"]) == 50
        assert response.data["next"]
        response = client.get(
            "/api/v1/notifications/" + ("?" if not query else query + "&") + "page_size=9999"
        )
        assert len(response.data["notifications"]) == 500


def test_xlsx_rejects_excess_columns():
    wb = Workbook()
    ws = wb.active
    headers = ["name"] + [f"field{i}" for i in range(MAX_IMPORT_COLUMNS)]
    ws.append(headers)
    ws.append(["test"])
    stream = BytesIO()
    wb.save(stream)
    upload = SimpleUploadedFile("input.xlsx", stream.getvalue())
    with pytest.raises(ValidationError):
        read_xlsx_records(upload, headers)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "scope,url,method,payload",
    [
        ("bulk_import", "/api/v1/animals/import/", "post", {}),
        ("export", "/api/v1/exports/request/", "post", {"module": "animales", "row_count": 1}),
        (
            "export",
            "/api/v1/notifications/log-csv/",
            "post",
            {"action": "exportacion", "module": "animales", "row_count": 1},
        ),
        ("sync", "/api/v1/sync/", "get", None),
    ],
)
def test_costly_operations_are_throttled(api, scope, url, method, payload):
    client, _, _ = api
    with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {scope: "1/min"}):
        call = getattr(client, method)
        first = call(url, payload, format="json") if payload is not None else call(url)
        second = call(url, payload, format="json") if payload is not None else call(url)
    assert first.status_code != 429
    assert second.status_code == 429


@pytest.mark.django_db
def test_recent_notifications_have_bounded_pages(api):
    client, tenant, user = api
    Notification.objects.bulk_create(
        [
            Notification(
                tenant=tenant, recipient=user, type=Notification.Type.ANIMAL_CREATED, message=str(i)
            )
            for i in range(21)
        ]
    )
    response = client.get("/api/v1/notifications/recent/?page_size=1000")
    assert len(response.data["results"]) == 10
    assert response.data["next"]
    response = client.get("/api/v1/notifications/recent/?page=3")
    assert len(response.data["results"]) == 1
    assert response.data["next"] is None


@pytest.mark.django_db
def test_finance_detail_paginates_without_changing_total(api):
    client, _, _ = api
    rows = [{"amount": 1, "model": "sale", "id": str(i)} for i in range(501)]
    with patch("finance.views.detail_rows", return_value=rows):
        response = client.get("/api/v1/finance/summary/detail/?figure=ventas&page_size=9999")
    assert response.status_code == 200, response.data
    assert len(response.data["results"]) == 500
    assert response.data["count"] == 501
    assert response.data["total"] == 501
    assert response.data["next"]


def test_import_actions_use_bounded_parser_and_shared_throttle():
    from django.urls import resolve

    from core.spreadsheet import BoundedImportJSONParser

    paths = [
        "/api/v1/animals/import/",
        "/api/v1/crops/import/",
        "/api/v1/inventory/supplies/import/",
        "/api/v1/inventory/tools/import/",
        "/api/v1/production/batches/import/",
        "/api/v1/health/vaccines/import/",
    ]
    for path in paths:
        match = resolve(path)
        assert match.func.initkwargs["throttle_scope"] == "bulk_import"
        assert BoundedImportJSONParser in match.func.initkwargs["parser_classes"]


@pytest.mark.django_db
def test_large_json_is_rejected_at_import_endpoint(api, monkeypatch):
    from core import spreadsheet

    client, _, _ = api
    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_JSON_BYTES", 128)
    response = client.post(
        "/api/v1/animals/import/", {"records": [{"name": "x" * 256}]}, format="json"
    )
    assert response.status_code == 400, response.data
    assert "MB" in response.data["detail"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "scope,url,method,payload",
    [
        ("bulk_operation", "/api/v1/animals/bulk-delete/", "post", {"ids": []}),
        ("costly_read", "/api/v1/dashboard/", "get", None),
    ],
)
def test_other_costly_operations_are_throttled(api, scope, url, method, payload):
    client, _, _ = api
    with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {scope: "1/min"}):
        call = getattr(client, method)
        first = call(url, payload, format="json") if payload is not None else call(url)
        second = call(url, payload, format="json") if payload is not None else call(url)
    assert first.status_code != 429
    assert second.status_code == 429


@pytest.mark.django_db
def test_animal_health_history_is_paginated(api):
    from django.utils import timezone

    from animals.models import Animal
    from health.models import VaccineRecord

    client, tenant, _ = api
    animal = Animal.objects.create(
        tenant=tenant,
        code="AN1",
        name="Cow",
        type="bovino",
        breed="Holstein",
        birth_date="2020-01-01",
        weight_kg=100,
        purchase_price=0,
    )
    VaccineRecord.objects.bulk_create(
        [
            VaccineRecord(
                tenant=tenant, animal=animal, vaccine_name="Test", applied_at=timezone.now()
            )
            for _ in range(55)
        ]
    )
    response = client.get(f"/api/v1/animals/{animal.pk}/health/")
    assert response.status_code == 200, response.data
    assert response.data["count"] == 55
    assert len(response.data["vaccinations"]) == 50
    assert response.data["next"]
    response = client.get(f"/api/v1/animals/{animal.pk}/health/?page=2")
    assert len(response.data["vaccinations"]) == 5


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["crop", "animal"])
def test_profitability_results_are_paginated(api, kind):
    from datetime import date
    from types import SimpleNamespace

    client, _, _ = api
    if kind == "crop":
        obj = SimpleNamespace(
            pk="id",
            code="C",
            type="bebidas",
            name="Coffee",
            variety="v",
            location="l",
            status="activo",
            close_reason="",
            closed_at=None,
            loss_cause="",
            planting_date=date(2020, 1, 1),
            area_hectares=1,
            facility_id=None,
        )
        row = {
            "crop": obj,
            "batches": 1,
            "revenue": 0,
            "planting_cost": 0,
            "maintenance_cost": 0,
            "supplies_cost": 0,
            "total_cost": 0,
            "profit": 0,
            "margin_pct": None,
        }
    else:
        obj = SimpleNamespace(
            pk="id",
            code="A",
            name="Cow",
            type="bovino",
            breed="x",
            acquired_at=None,
            exited_at=None,
            facility_id=None,
        )
        row = {
            "animal": obj,
            "revenue": 0,
            "purchase_cost": 0,
            "health_cost": 0,
            "total_cost": 0,
            "profit": 0,
            "margin_pct": None,
        }
    with patch(f"finance.views.{kind}_profitability", return_value=[row] * 501):
        response = client.get(f"/api/v1/finance/{kind}-profitability/?page_size=9999")
    assert response.status_code == 200, response.data
    assert response.data["count"] == 501
    assert len(response.data["results"]) == 500
    assert response.data["next"]


@pytest.mark.django_db
def test_import_throttle_is_per_user(api):
    first, tenant, _ = api
    second_user = User.objects.create_user(
        email="other-limits@example.com", password="pass1234", tenant=tenant, role="admin"
    )
    token = CustomTokenObtainPairSerializer.get_token(second_user)
    second = APIClient()
    second.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"bulk_import": "1/min"}):
        assert first.post("/api/v1/animals/import/", {}, format="json").status_code == 400
        assert first.post("/api/v1/animals/import/", {}, format="json").status_code == 429
        assert second.post("/api/v1/animals/import/", {}, format="json").status_code == 400
