"""La próxima dosis (`expires_at`) no puede ser anterior al día de aplicación.

Por REST, por importe y por el push de `/sync/` (comparten serializer). Se
comparan fechas locales de Bogotá y el mismo día vale. Solo se valida lo que
cambia: un registro anterior que ya incumple la regla sigue editable mientras no
se le cambie ninguna de las dos fechas.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from health.serializers import NEXT_DOSE_BEFORE_APPLIED_MSG

pytestmark = pytest.mark.django_db

VACCINES_URL = "/api/v1/health/vaccines/"
IMPORT_URL = f"{VACCINES_URL}import/"
SYNC_URL = "/api/v1/sync/"

MESSAGE = "La fecha de la próxima dosis no puede ser anterior a la fecha de aplicación."


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.fixture
def world():
    tenant = Tenant.objects.create(name="Finca Fechas")
    admin = User.objects.create_user(
        email="admin@fechas.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    animal = Animal.objects.create(
        tenant=tenant,
        code="ANI-1",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450"),
        location="Potrero 1",
        purchase_price=Decimal("0"),
    )
    return {"tenant": tenant, "admin": admin, "animal": animal}


def _body(world, applied_at, expires_at, **extra):
    return {
        "animal": str(world["animal"].pk),
        "vaccine_name": "Aftosa",
        "applied_at": applied_at,
        "expires_at": expires_at,
        **extra,
    }


def _post(world, applied_at, expires_at):
    return _client(world["admin"]).post(
        VACCINES_URL, _body(world, applied_at, expires_at), format="json"
    )


def _legacy(world):
    """Un registro de antes de la regla: la próxima dosis cae antes de la aplicación."""
    return VaccineRecord.objects.create(
        tenant=world["tenant"],
        animal=world["animal"],
        vaccine_name="Aftosa",
        applied_at=datetime(2026, 3, 10, 15, 0, tzinfo=UTC),
        expires_at=date(2026, 3, 1),
        dose=Decimal("2"),
        unit="ml",
        result="exitoso",
        treatment_cost=Decimal("0"),
    )


def _push(world, record):
    resp = _client(world["admin"]).post(SYNC_URL, {"vaccine_records": [record]}, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def test_the_message_is_the_one_the_front_mirrors():
    assert NEXT_DOSE_BEFORE_APPLIED_MSG == MESSAGE
    assert "—" not in MESSAGE


# ── Alta ──────────────────────────────────────────────────────────────────────


class TestCreate:
    def test_a_next_dose_before_the_application_is_refused(self, world):
        resp = _post(world, "2026-03-10T08:00:00-05:00", "2026-03-09")

        assert resp.status_code == 400
        assert resp.json()["errors"] == {"expires_at": [MESSAGE]}
        assert not VaccineRecord.objects.exists()

    @pytest.mark.parametrize("expires_at", ["2026-03-10", "2026-03-11", "2027-03-10"])
    def test_the_same_day_or_later_is_accepted(self, world, expires_at):
        resp = _post(world, "2026-03-10T08:00:00-05:00", expires_at)

        assert resp.status_code == 201, resp.content

    def test_the_application_day_is_the_one_in_bogota(self, world):
        # 02:00 UTC del 11 son las 21:00 del 10 en Bogotá: el 10 es el mismo día.
        resp = _post(world, "2026-03-11T02:00:00Z", "2026-03-10")

        assert resp.status_code == 201, resp.content

    def test_late_at_night_in_bogota_is_not_the_utc_day(self, world):
        # 23:30 del 10 en Bogotá ya es el 11 en UTC: la próxima dosis del 10 vale,
        # la del 9 no.
        assert _post(world, "2026-03-10T23:30:00-05:00", "2026-03-10").status_code == 201
        assert _post(world, "2026-03-10T23:30:00-05:00", "2026-03-09").status_code == 400


# ── Edición ───────────────────────────────────────────────────────────────────


class TestUpdate:
    @pytest.fixture
    def record_id(self, world):
        resp = _post(world, "2026-03-10T08:00:00-05:00", "2026-09-10")
        assert resp.status_code == 201, resp.content
        return resp.data["id"]

    def _patch(self, world, record_id, **body):
        return _client(world["admin"]).patch(f"{VACCINES_URL}{record_id}/", body, format="json")

    def test_moving_the_next_dose_before_the_application_is_refused(self, world, record_id):
        resp = self._patch(world, record_id, expires_at="2026-03-09")

        assert resp.status_code == 400
        assert resp.json()["errors"] == {"expires_at": [MESSAGE]}
        assert VaccineRecord.objects.get(pk=record_id).expires_at == date(2026, 9, 10)

    def test_moving_the_application_after_the_next_dose_is_refused(self, world, record_id):
        self._patch(world, record_id, expires_at="2026-03-12")

        resp = self._patch(world, record_id, applied_at="2026-03-13T08:00:00-05:00")

        assert resp.status_code == 400
        assert resp.json()["errors"] == {"expires_at": [MESSAGE]}

    def test_a_valid_change_of_dates_is_accepted(self, world, record_id):
        resp = self._patch(
            world, record_id, applied_at="2026-03-12T08:00:00-05:00", expires_at="2026-03-12"
        )

        assert resp.status_code == 200, resp.content

    def test_a_legacy_record_stays_editable_without_its_dates(self, world):
        record = _legacy(world)

        resp = self._patch(world, record.pk, dose="3", next_dose_applied=True)

        assert resp.status_code == 200, resp.content
        record.refresh_from_db()
        assert record.dose == Decimal("3")
        assert record.next_dose_applied is True

    def test_a_legacy_record_stays_editable_when_its_dates_are_resent(self, world):
        # El formulario y el outbox reenvían el registro entero, fechas incluidas.
        record = _legacy(world)

        resp = self._patch(
            world,
            record.pk,
            dose="3",
            applied_at="2026-03-10T10:00:00-05:00",
            expires_at="2026-03-01",
        )

        assert resp.status_code == 200, resp.content

    def test_a_legacy_record_may_change_the_hour_of_the_application(self, world):
        record = _legacy(world)

        resp = self._patch(world, record.pk, applied_at="2026-03-10T18:45:00-05:00")

        assert resp.status_code == 200, resp.content

    def test_a_legacy_record_that_changes_a_date_must_end_valid(self, world):
        record = _legacy(world)

        still_wrong = self._patch(world, record.pk, expires_at="2026-03-05")
        fixed = self._patch(world, record.pk, expires_at="2026-03-10")

        assert still_wrong.status_code == 400
        assert still_wrong.json()["errors"] == {"expires_at": [MESSAGE]}
        assert fixed.status_code == 200, fixed.content

    def test_a_full_put_follows_the_same_rule(self, world):
        record = _legacy(world)
        body = _body(
            world,
            "2026-03-10T10:00:00-05:00",
            "2026-03-01",
            dose="2",
            unit="ml",
            result="exitoso",
            treatment_cost="0",
        )
        client = _client(world["admin"])

        same = client.put(f"{VACCINES_URL}{record.pk}/", body, format="json")
        worse = client.put(
            f"{VACCINES_URL}{record.pk}/", {**body, "expires_at": "2026-02-01"}, format="json"
        )

        assert same.status_code == 200, same.content
        assert worse.status_code == 400


# ── Importe ───────────────────────────────────────────────────────────────────


class TestImport:
    def _row(self, applied_at, expires_at):
        return {
            "animal_code": "ANI-1",
            "vaccine_name": "Aftosa",
            "applied_at": applied_at,
            "expires_at": expires_at,
            "dose": "2",
            "unit": "ml",
            "result": "exitoso",
        }

    def test_a_row_with_the_next_dose_before_the_application_fails_the_file(self, world):
        rows = [self._row("2026-03-10", "2026-09-10"), self._row("2026-03-10", "2026-03-09")]

        resp = _client(world["admin"]).post(IMPORT_URL, {"records": rows}, format="json")

        assert resp.status_code == 400
        body = resp.json()
        assert body["status"] == "VALIDATION_FAILED"
        assert body["error_rows"] == [2]
        assert body["errors"][0]["fields"] == {
            "expires_at": [f"Campo 'Fecha de vencimiento': {MESSAGE}"]
        }
        assert not VaccineRecord.objects.exists()

    def test_the_same_day_is_imported(self, world):
        rows = [self._row("2026-03-10", "2026-03-10")]

        resp = _client(world["admin"]).post(IMPORT_URL, {"records": rows}, format="json")

        assert resp.status_code == 201, resp.content


# ── /sync/ ────────────────────────────────────────────────────────────────────


class TestSync:
    def _queued(self, world, applied_at, expires_at):
        return {
            "id": str(uuid.uuid4()),
            "version": 1,
            **_body(world, applied_at, expires_at),
        }

    def test_a_pushed_creation_is_rejected(self, world):
        record = self._queued(world, "2026-03-10T08:00:00", "2026-03-09")

        data = _push(world, record)

        assert data["accepted"] == []
        (rejected,) = data["rejected"]
        assert rejected["id"] == record["id"]
        assert rejected["errors"] == {"expires_at": [MESSAGE]}
        assert not VaccineRecord.objects.exists()

    def test_a_pushed_creation_on_the_same_day_is_accepted(self, world):
        record = self._queued(world, "2026-03-10T08:00:00", "2026-03-10")

        assert _push(world, record)["accepted"] == [record["id"]]

    def test_a_pushed_edit_that_breaks_the_rule_is_rejected(self, world):
        record = self._queued(world, "2026-03-10T08:00:00", "2026-09-10")
        _push(world, record)

        data = _push(world, {**record, "expires_at": "2026-03-01"})

        (rejected,) = data["rejected"]
        assert rejected["errors"] == {"expires_at": [MESSAGE]}
        assert VaccineRecord.objects.get(pk=record["id"]).expires_at == date(2026, 9, 10)

    def test_a_pushed_edit_of_a_legacy_record_keeps_its_dates(self, world):
        legacy = _legacy(world)
        # El outbox manda el registro entero, con las fechas que ya tenía.
        edit = {
            "id": str(legacy.pk),
            "version": 1,
            "dose": "3",
            "applied_at": "2026-03-10T10:00:00",
            "expires_at": "2026-03-01",
        }

        data = _push(world, edit)

        assert data["accepted"] == [str(legacy.pk)]
        legacy.refresh_from_db()
        assert legacy.dose == Decimal("3")
