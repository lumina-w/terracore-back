"""Closing a crop's cycle, reopening it, partial losses and what depends on them."""

import importlib
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from django.apps import apps as django_apps
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from crops.models import Crop
from production.models import ProductionBatch

CROPS_URL = "/api/v1/crops/"
BATCHES_URL = "/api/v1/production/batches/"
TODAY = timezone.localdate()


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def admin(db):
    tenant = Tenant.objects.create(name="FincaCiclos", plan="profesional")
    return User.objects.create_user(
        email="admin@ciclos.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


def _crop(tenant, code="CER-001", **kwargs):
    defaults = {
        "type": "cereales",
        "name": "Maíz",
        "variety": "ICA V-109",
        "location": "Lote 3",
        "area_hectares": Decimal("3.00"),
        "planting_date": date(2026, 1, 10),
    }
    defaults.update(kwargs)
    return Crop.objects.create(tenant=tenant, code=code, **defaults)


def _patch(admin, crop, body):
    return _client(admin).patch(f"{CROPS_URL}{crop.id}/", body, format="json")


# ── closing and reopening ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body,status",
    [
        ({"close_reason": "cosecha_final"}, "cosechado"),
        ({"close_reason": "perdida_total", "loss_cause": "clima"}, "perdido"),
        ({"close_reason": "renovacion"}, "otro"),
        ({"close_reason": "otro", "close_note": "Se arrendó el lote"}, "otro"),
    ],
)
def test_closing_sets_the_status_from_the_reason(admin, body, status):
    crop = _crop(admin.tenant)

    response = _patch(admin, crop, {**body, "closed_at": "2026-05-20"})

    assert response.status_code == 200, response.data
    crop.refresh_from_db()
    assert crop.status == status
    assert crop.closed_at == date(2026, 5, 20)
    assert response.data["status"] == status


def test_reopening_clears_the_closure_together(admin):
    crop = _crop(
        admin.tenant,
        close_reason="perdida_total",
        closed_at=date(2026, 3, 1),
        loss_cause="plaga_enfermedad",
        close_note="Roya",
        status="perdido",
    )

    response = _patch(admin, crop, {"close_reason": None})

    assert response.status_code == 200, response.data
    crop.refresh_from_db()
    assert (crop.close_reason, crop.closed_at, crop.loss_cause, crop.close_note) == (
        None,
        None,
        "",
        "",
    )
    assert crop.status == "activo"


@pytest.mark.parametrize(
    "body,field",
    [
        ({"close_reason": "cosecha_final"}, "closed_at"),
        ({"closed_at": "2026-05-20"}, "close_reason"),
        ({"close_reason": "cosecha_final", "closed_at": "2026-01-01"}, "closed_at"),
        (
            {"close_reason": "cosecha_final", "closed_at": (TODAY + timedelta(days=1)).isoformat()},
            "closed_at",
        ),
        ({"close_reason": "perdida_total", "closed_at": "2026-05-20"}, "loss_cause"),
        (
            {"close_reason": "cosecha_final", "closed_at": "2026-05-20", "loss_cause": "clima"},
            "loss_cause",
        ),
        ({"close_reason": "otro", "closed_at": "2026-05-20", "close_note": "  "}, "close_note"),
    ],
)
def test_an_incomplete_closure_is_refused(admin, body, field):
    crop = _crop(admin.tenant)

    response = _patch(admin, crop, body)

    assert response.status_code == 400
    assert field in response.data["errors"], response.data
    crop.refresh_from_db()
    assert crop.close_reason is None and crop.status == "activo"


def test_status_is_read_only(admin):
    crop = _crop(admin.tenant)

    response = _patch(admin, crop, {"status": "cosechado"})

    assert response.status_code == 200
    crop.refresh_from_db()
    assert crop.status == "activo"


def test_planting_date_cannot_move_past_the_closure(admin):
    crop = _crop(
        admin.tenant, close_reason="cosecha_final", closed_at=date(2026, 4, 1), status="cosechado"
    )

    response = _patch(admin, crop, {"planting_date": "2026-04-02"})

    assert response.status_code == 400
    assert "planting_date" in response.data["errors"]


def test_a_crop_closed_before_the_rules_keeps_editing(admin):
    # The migration closed it as "otro" with its own note; touching the note is fine,
    # and editing the variety does not re-check the closure.
    crop = _crop(
        admin.tenant, close_reason="otro", closed_at=date(2026, 2, 1), status="otro", close_note=""
    )

    assert _patch(admin, crop, {"variety": "Nueva"}).status_code == 200


def test_closed_filter(admin):
    _crop(admin.tenant, "CER-001")
    _crop(
        admin.tenant,
        "CER-002",
        close_reason="cosecha_final",
        closed_at=date(2026, 5, 1),
        status="cosechado",
    )
    client = _client(admin)

    def codes(query):
        data = client.get(f"{CROPS_URL}{query}").data
        rows = data["results"] if isinstance(data, dict) else data
        return sorted(r["code"] for r in rows)

    assert codes("?closed=false") == ["CER-001"]
    assert codes("?closed=true") == ["CER-002"]
    assert codes("") == ["CER-001", "CER-002"]


# ── partial losses ───────────────────────────────────────────────────────────


def test_partial_losses_are_kept_and_normalized(admin):
    crop = _crop(admin.tenant)

    response = _patch(
        admin,
        crop,
        {
            "partial_losses": [
                {
                    "date": "2026-03-02",
                    "area_hectares": "0.5",
                    "cause": "clima",
                    "note": " Helada ",
                },
                {"date": "2026-04-10", "area_hectares": 1, "cause": "plaga_enfermedad"},
            ]
        },
    )

    assert response.status_code == 200, response.data
    crop.refresh_from_db()
    assert crop.partial_losses == [
        {"date": "2026-03-02", "area_hectares": "0.50", "cause": "clima", "note": "Helada"},
        {"date": "2026-04-10", "area_hectares": "1.00", "cause": "plaga_enfermedad", "note": ""},
    ]
    assert crop.status == "activo"


@pytest.mark.parametrize(
    "loss",
    [
        {"date": "2026-03-02", "area_hectares": "0", "cause": "clima"},
        {"date": "2026-03-02", "area_hectares": "0.555", "cause": "clima"},
        {"date": "2026-03-02", "area_hectares": "abc", "cause": "clima"},
        {"date": "2026-03-02", "area_hectares": "1", "cause": "sequia"},
        {"date": "02/03/2026", "area_hectares": "1", "cause": "clima"},
        {"date": (TODAY + timedelta(days=1)).isoformat(), "area_hectares": "1", "cause": "clima"},
        {"date": "2025-12-31", "area_hectares": "1", "cause": "clima"},
    ],
)
def test_an_unreadable_partial_loss_is_refused(admin, loss):
    crop = _crop(admin.tenant)

    response = _patch(admin, crop, {"partial_losses": [loss]})

    assert response.status_code == 400
    assert "partial_losses" in response.data["errors"], response.data


def test_partial_losses_cannot_cover_the_whole_area(admin):
    crop = _crop(admin.tenant, area_hectares=Decimal("2.00"))

    response = _patch(
        admin,
        crop,
        {
            "partial_losses": [
                {"date": "2026-03-02", "area_hectares": "1.20", "cause": "clima"},
                {"date": "2026-03-05", "area_hectares": "0.80", "cause": "clima"},
            ]
        },
    )

    assert response.status_code == 400
    assert "Pérdida total" in response.data["errors"]["partial_losses"][0]


def test_area_cannot_shrink_below_the_losses(admin):
    crop = _crop(
        admin.tenant,
        partial_losses=[
            {"date": "2026-03-02", "area_hectares": "1.50", "cause": "clima", "note": ""}
        ],
    )

    response = _patch(admin, crop, {"area_hectares": "1.50"})

    assert response.status_code == 400
    assert "partial_losses" in response.data["errors"]


# ── production after the closure ─────────────────────────────────────────────


def _batch_body(crop, day):
    return {
        "product_type": "cultivo",
        "quantity": "10",
        "unit": "kg",
        "date": day,
        "crop": str(crop.id),
        "hours_worked": "1",
    }


def test_a_batch_after_the_closing_day_is_refused(admin):
    crop = _crop(
        admin.tenant, close_reason="cosecha_final", closed_at=date(2026, 5, 1), status="cosechado"
    )
    client = _client(admin)

    late = client.post(BATCHES_URL, _batch_body(crop, "2026-05-02"), format="json")
    on_time = client.post(BATCHES_URL, _batch_body(crop, "2026-05-01"), format="json")

    assert late.status_code == 400
    assert "cerró su ciclo el 01/05/2026" in late.data["errors"]["crop"][0]
    assert on_time.status_code == 201, on_time.data


def test_an_older_batch_on_a_closed_crop_still_edits(admin):
    crop = _crop(admin.tenant)
    batch = ProductionBatch.objects.create(
        tenant=admin.tenant,
        product_type="cultivo",
        quantity=Decimal("10"),
        unit="kg",
        date=date(2026, 4, 1),
        crop=crop,
    )
    Crop.objects.filter(pk=crop.pk).update(
        close_reason="cosecha_final", closed_at=date(2026, 3, 1), status="cosechado"
    )
    crop.refresh_from_db()
    serializer_cls = importlib.import_module("production.serializers").ProductionBatchSerializer
    request = type("R", (), {"tenant": admin.tenant, "user": admin})()

    edit = serializer_cls(
        batch, data={"notes": "Revisado"}, partial=True, context={"request": request}
    )

    assert edit.is_valid(), edit.errors


# ── the data migration ───────────────────────────────────────────────────────


def test_migration_closes_the_crops_by_their_old_status(admin):
    migration = importlib.import_module("crops.migrations.0007_close_crops_by_status")
    edited = timezone.make_aware(datetime(2026, 6, 15, 12, 0))
    rows = {
        status: _crop(admin.tenant, f"CER-{i:03d}", status=status)
        for i, status in enumerate(["activo", "cosechado", "perdido", "otro"], start=1)
    }
    Crop.objects.update(updated_at=edited)
    early = _crop(admin.tenant, "CER-009", status="cosechado", planting_date=date(2026, 7, 1))
    Crop.objects.filter(pk=early.pk).update(updated_at=edited)

    migration.close_by_status(django_apps, None)

    def reload(c):
        return Crop.objects.get(pk=c.pk)

    assert reload(rows["activo"]).close_reason is None
    cosechado = reload(rows["cosechado"])
    assert (cosechado.close_reason, cosechado.closed_at) == ("cosecha_final", date(2026, 6, 15))
    assert cosechado.version == 2
    perdido = reload(rows["perdido"])
    assert (perdido.close_reason, perdido.loss_cause) == ("perdida_total", "otra")
    otro = reload(rows["otro"])
    assert otro.close_reason == "otro" and otro.close_note == migration.LEGACY_NOTE
    # never before the planting date
    assert reload(early).closed_at == date(2026, 7, 1)


# ── offline and finance ──────────────────────────────────────────────────────


def test_closure_and_losses_travel_through_sync(admin):
    crop = _crop(admin.tenant)
    loss = {"date": "2026-03-02", "area_hectares": "0.75", "cause": "clima", "note": ""}

    response = _client(admin).post(
        "/api/v1/sync/",
        {
            "crops": [
                {
                    "id": str(crop.id),
                    "version": 1,
                    "partial_losses": [loss],
                    "close_reason": "perdida_total",
                    "loss_cause": "plaga_enfermedad",
                    "closed_at": "2026-05-01",
                }
            ]
        },
        format="json",
    )

    assert response.status_code == 200, response.content
    assert response.json()["accepted"] == [str(crop.id)], response.json()
    crop.refresh_from_db()
    assert crop.status == "perdido" and crop.partial_losses == [loss]


def test_profitability_says_how_the_cycle_ended(admin):
    _crop(
        admin.tenant,
        close_reason="perdida_total",
        closed_at=date(2026, 5, 1),
        loss_cause="clima",
        status="perdido",
    )

    response = _client(admin).get("/api/v1/finance/crop-profitability/")

    assert response.status_code == 200, response.data
    row = response.data["results"][0]
    assert (row["close_reason"], row["closed_at"], row["loss_cause"]) == (
        "perdida_total",
        "2026-05-01",
        "clima",
    )
