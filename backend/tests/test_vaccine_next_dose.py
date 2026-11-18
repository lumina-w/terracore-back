"""Salud animal: dos fechas, dos estados independientes.

`applied_at` / `result` describen la dosis ya aplicada (nunca futura). `expires_at`
(la próxima dosis) tiene su propio estado, `next_dose_applied`: `result` ya no
decide si una próxima dosis está vencida o por vencer.
"""

import importlib
from datetime import timedelta

import pytest
from django.apps import apps
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from health.models import VaccineRecord

pytestmark = pytest.mark.no_default_costs

URL = "/api/v1/health/vaccines/"
TODAY = timezone.localdate()


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Vacunas", plan="semilla")
    facility = Facility.objects.create(tenant=tenant, name="Sede")
    admin = User.objects.create_user(
        email="a@vac.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    animal = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code="A",
        name="A",
        type="bovino",
        breed="x",
        birth_date=TODAY - timedelta(days=900),
        weight_kg=1,
        location="x",
        purchase_price=0,
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "animal": animal, "client": client, "admin": admin}


def _record(w, days, applied=False, result="exitoso", **extra):
    return VaccineRecord.objects.create(
        tenant=w["tenant"],
        animal=w["animal"],
        vaccine_name="Aftosa",
        applied_at=timezone.now() - timedelta(days=60),
        expires_at=TODAY + timedelta(days=days),
        result=result,
        next_dose_applied=applied,
        **extra,
    )


def _event_fields(w):
    return {
        "event_type": "vacunacion",
        "responsible": str(w["admin"].id),
        "hours_worked": "1",
    }


def _body(w, **extra):
    return {
        "animal": str(w["animal"].id),
        "vaccine_name": "Aftosa",
        "applied_at": timezone.now().isoformat(),
        "expires_at": (TODAY + timedelta(days=10)).isoformat(),
        "result": "exitoso",
        "dose": "2",
        "unit": "ml",
        "treatment_cost": "0",
        **_event_fields(w),
        **extra,
    }


@pytest.mark.django_db
class TestStates:
    def test_result_exitoso_no_longer_hides_the_next_dose(self, world):
        r5 = _record(world, 5)
        r30 = _record(world, 30)
        assert r5.is_due_soon and r30.is_due_soon
        assert not r5.is_expired
        ids = {r["id"] for r in world["client"].get(f"{URL}?due_soon=true").data}
        assert ids == {str(r5.id), str(r30.id)}

    def test_beyond_30_days_is_neither(self, world):
        r = _record(world, 31)
        assert not r.is_due_soon and not r.is_expired

    def test_passed_and_not_applied_is_vencida_whatever_the_result(self, world):
        a = _record(world, -3, result="exitoso")
        b = _record(world, -3, result="reaccion")
        assert a.is_expired and b.is_expired
        ids = {r["id"] for r in world["client"].get(f"{URL}?expired=true").data}
        assert ids == {str(a.id), str(b.id)}

    def test_passed_and_applied_is_ignored(self, world):
        r = _record(world, -3, applied=True)
        assert not r.is_expired and not r.is_due_soon
        assert world["client"].get(f"{URL}?expired=true").data == []

    def test_due_soon_applied_is_ignored(self, world):
        r = _record(world, 5, applied=True)
        assert not r.is_due_soon
        assert world["client"].get(f"{URL}?due_soon=true").data == []

    def test_today_is_due_soon_not_expired(self, world):
        r = _record(world, 0)
        assert r.is_due_soon and not r.is_expired

    def test_dashboard_counts_follow_the_new_rules(self, world):
        _record(world, 5)
        _record(world, -2)
        _record(world, -2, applied=True)
        data = world["client"].get("/api/v1/dashboard/").data
        assert data["vaccines_due_soon"] == 1
        assert data["vaccines_expired"] == 1

    def test_serializer_exposes_the_flag_and_read_only_states(self, world):
        r = _record(world, -3)
        row = world["client"].get(f"{URL}{r.id}/").data
        assert row["next_dose_applied"] is False
        assert row["is_expired"] is True
        resp = world["client"].patch(
            f"{URL}{r.id}/", {"next_dose_applied": True, "is_expired": False}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["next_dose_applied"] is True
        assert resp.data["is_expired"] is False

    def test_animal_health_view_skips_applied_boosters(self, world):
        _record(world, 5, applied=True)
        _record(world, 7)
        data = world["client"].get(f"/api/v1/animals/{world['animal'].id}/health/").data
        assert len(data["upcoming_boosters"]) == 1


@pytest.mark.django_db
class TestAppliedAtAndResult:
    def test_future_applied_at_is_refused(self, world):
        tomorrow = (timezone.now() + timedelta(days=1)).isoformat()
        resp = world["client"].post(URL, _body(world, applied_at=tomorrow), format="json")
        assert resp.status_code == 400
        assert "applied_at" in resp.data["errors"]

    def test_today_is_accepted_even_later_than_now(self, world):
        end_of_today = timezone.localtime().replace(hour=23, minute=59, second=0, microsecond=0)
        resp = world["client"].post(
            URL, _body(world, applied_at=end_of_today.isoformat()), format="json"
        )
        assert resp.status_code == 201, resp.data

    def test_future_applied_at_through_import_and_sync(self, world):
        row = {
            "animal_code": "A",
            "vaccine_name": "Aftosa",
            "applied_at": (TODAY + timedelta(days=2)).isoformat(),
            "expires_at": (TODAY + timedelta(days=30)).isoformat(),
            "result": "exitoso",
            "dose": "1",
            "unit": "ml",
            "treatment_cost": "0",
            **_event_fields(world),
        }
        resp = world["client"].post(f"{URL}import/", {"records": [row]}, format="json")
        assert resp.status_code == 400
        record = {
            "id": "5d6a7e55-0c55-4e31-8d8b-0a0a0a0a0a0a",
            "version": 1,
            **_body(world, applied_at=row["applied_at"]),
        }
        resp = world["client"].post("/api/v1/sync/", {"vaccine_records": [record]}, format="json")
        assert resp.data["accepted"] == []
        assert "applied_at" in resp.data["rejected"][0]["errors"]

    def test_new_record_cannot_be_pendiente_or_without_result(self, world):
        resp = world["client"].post(URL, _body(world, result="pendiente"), format="json")
        assert resp.status_code == 400 and "result" in resp.data["errors"]
        body = {k: v for k, v in _body(world).items() if k != "result"}
        resp = world["client"].post(URL, body, format="json")
        assert resp.status_code == 400 and "result" in resp.data["errors"]
        assert (
            world["client"].post(URL, _body(world, result="reaccion"), format="json").status_code
            == 201
        )

    def test_legacy_pendiente_stays_readable_and_editable(self, world):
        r = _record(world, 5, result="pendiente")
        resp = world["client"].patch(f"{URL}{r.id}/", {"unit": "ml"}, format="json")
        assert resp.status_code == 200
        assert resp.data["result"] == "pendiente"


@pytest.mark.django_db
class TestImportColumn:
    def _row(self, w, **extra):
        return {
            "animal_code": "A",
            "vaccine_name": "Aftosa",
            "applied_at": (TODAY - timedelta(days=1)).isoformat(),
            "expires_at": (TODAY + timedelta(days=30)).isoformat(),
            "result": "exitoso",
            "dose": "1",
            "unit": "ml",
            "treatment_cost": "0",
            **_event_fields(w),
            **extra,
        }

    def test_sí_no_and_default(self, world):
        c = world["client"]
        rows = [
            self._row(world, next_dose_applied="Sí"),
            self._row(world, next_dose_applied="No"),
            self._row(world),
        ]
        resp = c.post(f"{URL}import/", {"records": rows}, format="json")
        assert resp.status_code == 201, resp.data
        flags = sorted(VaccineRecord.objects.values_list("next_dose_applied", flat=True))
        assert flags == [False, False, True]

    def test_invalid_value_is_a_readable_error(self, world):
        resp = world["client"].post(
            f"{URL}import/",
            {"records": [self._row(world, next_dose_applied="tal vez")]},
            format="json",
        )
        assert resp.status_code == 400
        assert "Sí o No" in resp.data["errors"][0]["fields"]["next_dose_applied"][0]

    def test_notes_travel_in_the_import(self, world):
        resp = world["client"].post(
            f"{URL}import/", {"records": [self._row(world, notes="Lote de marzo")]}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert VaccineRecord.objects.get().notes == "Lote de marzo"

    def test_template_has_the_column(self, world):
        body = world["client"].get(f"{URL}import-template/").content.decode()
        header = body.splitlines()[0].split(",")
        assert "next_dose_applied" in header and "notes" in header


@pytest.mark.django_db
def test_backfill_marks_only_passed_exitoso_rows(world):
    migration = importlib.import_module("health.migrations.0012_vaccinerecord_next_dose_applied")
    legacy_ok = _record(world, -10, result="exitoso")
    legacy_pending = _record(world, -10, result="pendiente")
    legacy_reaction = _record(world, -10, result="reaccion")
    future_ok = _record(world, 10, result="exitoso")
    migration.backfill_applied_next_doses(apps, None)
    for r in (legacy_ok, legacy_pending, legacy_reaction, future_ok):
        r.refresh_from_db()
    assert legacy_ok.next_dose_applied is True
    assert legacy_pending.next_dose_applied is False
    assert legacy_reaction.next_dose_applied is False
    assert future_ok.next_dose_applied is False


@pytest.mark.django_db
class TestDoseDecimals:
    def test_dose_accepts_three_decimals(self, world):
        resp = world["client"].post(URL, _body(world, dose="0.125"), format="json")
        assert resp.status_code == 201, resp.data
        assert VaccineRecord.objects.get(pk=resp.data["id"]).dose == __import__("decimal").Decimal(
            "0.125"
        )

    def test_dose_refuses_four_decimals_by_rest_import_and_sync(self, world):
        c = world["client"]
        resp = c.post(URL, _body(world, dose="0.1255"), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["dose"] == ["Usa máximo 3 decimales."]
        row = {
            "animal_code": "A",
            "vaccine_name": "Aftosa",
            "applied_at": (TODAY - timedelta(days=1)).isoformat(),
            "expires_at": (TODAY + timedelta(days=30)).isoformat(),
            "result": "exitoso",
            "dose": "0.1255",
            "unit": "ml",
            "treatment_cost": "0",
            **_event_fields(world),
        }
        assert c.post(f"{URL}import/", {"records": [row]}, format="json").status_code == 400
        record = {
            "id": "6d6a7e55-0c55-4e31-8d8b-0a0a0a0a0a0b",
            "version": 1,
            **_body(world, dose="0.1255"),
        }
        resp = c.post("/api/v1/sync/", {"vaccine_records": [record]}, format="json")
        assert resp.data["accepted"] == []
        assert "dose" in resp.data["rejected"][0]["errors"]


@pytest.mark.django_db
class TestNotesAndNextDoseTime:
    def _payload(self, w, **extra):
        return {
            "animal": str(w["animal"].id),
            "vaccine_name": "Aftosa",
            "applied_at": timezone.now().isoformat(),
            "expires_at": str(TODAY + timedelta(days=30)),
            "dose": "2",
            "unit": "ml",
            "result": "exitoso",
            "treatment_cost": "0",
            **_event_fields(w),
            **extra,
        }

    def test_saves_notes_and_the_next_dose_time(self, world):
        resp = world["client"].post(
            URL, self._payload(world, notes="Tras el ordeño", expires_time="07:30"), format="json"
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["notes"] == "Tras el ordeño"
        assert resp.data["expires_time"] == "07:30:00"

    def test_both_are_optional(self, world):
        resp = world["client"].post(URL, self._payload(world), format="json")
        assert resp.status_code == 201, resp.data
        assert resp.data["notes"] == ""
        assert resp.data["expires_time"] is None

    def test_time_does_not_change_the_due_state(self, world):
        rec = _record(world, -1, expires_time="23:59")
        assert rec.is_expired is True

    def test_notes_are_capped(self, world):
        resp = world["client"].post(URL, self._payload(world, notes="x" * 501), format="json")
        assert resp.status_code == 400
        assert "notes" in resp.data["errors"]
