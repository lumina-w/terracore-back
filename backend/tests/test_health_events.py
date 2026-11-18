"""Salud animal as a shared history of typed health events.

Every event stores where the animal was on its date (location history), the
product dose is discounted in the stock's own unit (presentation equivalence),
a vaccination fulfils the pending next dose of the same vaccine, and deleting an
event undoes what creating it did.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal, AnimalLocation
from core.models import Tenant
from facilities.models import Facility
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply
from inventory.units import dose_to_stock

pytestmark = pytest.mark.no_default_costs

URL = "/api/v1/health/vaccines/"
TODAY = timezone.localdate()


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Eventos", plan="semilla")
    facility = Facility.objects.create(tenant=tenant, name="Norte")
    other = Facility.objects.create(tenant=tenant, name="Sur")
    admin = User.objects.create_user(
        email="a@ev.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    animal = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code="BOV-1",
        name="Lola",
        type="bovino",
        breed="x",
        birth_date=TODAY - timedelta(days=900),
        acquired_at=TODAY - timedelta(days=100),
        weight_kg=1,
        location="Potrero 1",
        purchase_price=0,
    )
    vaccine = Supply.objects.create(
        tenant=tenant,
        facility=facility,
        name="Aftosa",
        category="vacuna",
        quantity=Decimal("2"),
        unit="caja",
        unit_cost=Decimal("100000"),
        content_per_unit=Decimal("200"),
        content_unit="ml",
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {
        "tenant": tenant,
        "admin": admin,
        "facility": facility,
        "other": other,
        "animal": animal,
        "vaccine": vaccine,
        "client": client,
    }


def _body(w, **extra):
    return {
        "animal": str(w["animal"].id),
        "event_type": "vacunacion",
        "vaccine_name": "Aftosa",
        "applied_at": timezone.now().isoformat(),
        "result": "exitoso",
        "dose": "5",
        "unit": "ml",
        "treatment_cost": "0",
        "responsible": str(w["admin"].id),
        "hours_worked": "0",
        **extra,
    }


def _post(w, **extra):
    return w["client"].post(URL, _body(w, **extra), format="json")


class TestDoseToStock:
    def test_same_unit_is_the_dose(self, world):
        world["vaccine"].unit = "ml"
        assert dose_to_stock(world["vaccine"], Decimal("2.5"), "cc") == Decimal("2.5")

    def test_converts_with_the_equivalence(self, world):
        assert dose_to_stock(world["vaccine"], Decimal("5"), "ml") == Decimal("0.025")

    def test_tiny_dose_still_moves_the_minimum(self, world):
        assert dose_to_stock(world["vaccine"], Decimal("0.01"), "ml") == Decimal("0.001")

    def test_without_equivalence_it_refuses(self, world):
        world["vaccine"].content_per_unit = None
        world["vaccine"].content_unit = ""
        with pytest.raises(Exception, match="cuántos ml trae cada caja"):
            dose_to_stock(world["vaccine"], Decimal("5"), "ml")


class TestDoseDiscount:
    def test_create_discounts_the_converted_dose_and_links_the_movement(self, world):
        res = _post(world, dose_supply=str(world["vaccine"].id))
        assert res.status_code == 201, res.data
        assert res.data["dose_decreased"]["quantity_decreased"] == 0.025
        record = VaccineRecord.objects.get(pk=res.data["id"])
        assert record.dose_quantity == Decimal("0.025")
        assert record.dose_supply_unit == "caja"
        assert record.dose_unit_cost == Decimal("100000")
        assert record.dose_movement.cantidad == Decimal("0.025")
        assert record.product_cost == Decimal("2500.00")
        world["vaccine"].refresh_from_db()
        assert world["vaccine"].quantity == Decimal("1.975")

    def test_total_cost_adds_the_extra_cost(self, world):
        res = _post(world, dose_supply=str(world["vaccine"].id), treatment_cost="1000")
        assert Decimal(res.data["total_cost"]) == Decimal("3500.00")

    def test_decimal_dose(self, world):
        res = _post(world, dose_supply=str(world["vaccine"].id), dose="2.5")
        assert res.status_code == 201, res.data
        assert res.data["dose_decreased"]["quantity_decreased"] == 0.013

    def test_unconvertible_unit_is_a_400_and_nothing_moves(self, world):
        res = _post(world, dose_supply=str(world["vaccine"].id), unit="g")
        assert res.status_code == 400
        assert "dose" in res.data["errors"]
        assert not VaccineRecord.objects.exists()

    def test_delete_returns_the_dose(self, world):
        res = _post(world, dose_supply=str(world["vaccine"].id))
        world["client"].delete(f"{URL}{res.data['id']}/")
        world["vaccine"].refresh_from_db()
        assert world["vaccine"].quantity == Decimal("2")
        assert StockMovement.objects.filter(tipo="entrada", cantidad=Decimal("0.025")).exists()


class TestLocation:
    def test_new_animal_starts_its_history(self, world):
        entry = AnimalLocation.objects.get(animal=world["animal"])
        assert entry.since == TODAY - timedelta(days=100)
        assert entry.location == "Potrero 1"

    def test_a_move_adds_an_entry(self, world):
        animal = world["animal"]
        animal.location = "Potrero 2"
        animal.save()
        assert AnimalLocation.objects.filter(animal=animal).count() == 2

    def test_event_takes_the_place_of_its_date_not_the_current_one(self, world):
        animal = world["animal"]
        AnimalLocation.objects.create(
            tenant=world["tenant"],
            animal=animal,
            facility=world["other"],
            location="Potrero 9",
            since=TODAY - timedelta(days=10),
        )
        res = _post(world, applied_at=(timezone.now() - timedelta(days=20)).isoformat())
        assert res.status_code == 201, res.data
        assert res.data["location"] == "Potrero 1"
        assert str(res.data["facility"]) == str(world["facility"].id)
        res = _post(world)
        assert res.data["location"] == "Potrero 9"

    def test_a_later_move_keeps_the_stored_place(self, world):
        res = _post(world)
        animal = world["animal"]
        animal.location = "Potrero 3"
        animal.save()
        record = VaccineRecord.objects.get(pk=res.data["id"])
        assert record.location == "Potrero 1"

    def test_a_location_that_does_not_match_is_refused(self, world):
        res = _post(world, location="Potrero 7")
        assert res.status_code == 400
        assert "location" in res.data["errors"]

    def test_a_facility_that_does_not_match_is_refused(self, world):
        res = _post(world, facility=str(world["other"].id))
        assert res.status_code == 400
        assert "facility" in res.data["errors"]


class TestNextDose:
    def test_next_dose_is_optional(self, world):
        res = _post(world)
        assert res.status_code == 201, res.data
        assert res.data["expires_at"] is None
        assert res.data["is_expired"] is False

    def test_following_vaccination_fulfils_the_pending_dose(self, world):
        first = _post(
            world,
            applied_at=(timezone.now() - timedelta(days=30)).isoformat(),
            expires_at=(TODAY - timedelta(days=2)).isoformat(),
        )
        second = _post(world)
        previous = VaccineRecord.objects.get(pk=first.data["id"])
        assert previous.next_dose_applied is True
        assert previous.next_dose_applied_at == TODAY
        assert str(previous.next_dose_record_id) == second.data["id"]
        assert previous.is_expired is False

    def test_another_vaccine_does_not_fulfil_it(self, world):
        first = _post(
            world,
            applied_at=(timezone.now() - timedelta(days=30)).isoformat(),
            expires_at=(TODAY + timedelta(days=2)).isoformat(),
        )
        _post(world, vaccine_name="Brucelosis")
        assert VaccineRecord.objects.get(pk=first.data["id"]).next_dose_applied is False

    def test_deleting_the_follow_up_makes_the_dose_pending_again(self, world):
        first = _post(
            world,
            applied_at=(timezone.now() - timedelta(days=30)).isoformat(),
            expires_at=(TODAY + timedelta(days=2)).isoformat(),
        )
        second = _post(world)
        world["client"].delete(f"{URL}{second.data['id']}/")
        previous = VaccineRecord.objects.get(pk=first.data["id"])
        assert previous.next_dose_applied is False
        assert previous.next_dose_record_id is None


class TestEventTypes:
    def test_event_type_responsible_and_hours_are_required(self, world):
        body = _body(world)
        for field in ("event_type", "responsible", "hours_worked"):
            payload = {key: value for key, value in body.items() if key != field}
            res = world["client"].post(URL, payload, format="json")
            assert res.status_code == 400
            assert field in res.data["errors"]

    def test_review_needs_findings_not_a_vaccine(self, world):
        body = {
            "animal": str(world["animal"].id),
            "event_type": "revision",
            "applied_at": timezone.now().isoformat(),
            "treatment_cost": "0",
            "responsible": str(world["admin"].id),
            "hours_worked": "0",
        }
        res = world["client"].post(URL, body, format="json")
        assert res.status_code == 400
        assert set(res.data["errors"]) == {"findings"}
        body["findings"] = "Cojera leve"
        res = world["client"].post(URL, body, format="json")
        assert res.status_code == 201, res.data
        assert res.data["event_type"] == "revision"

    def test_status_change_updates_the_animal_and_delete_reverts_it(self, world):
        res = world["client"].post(
            URL,
            {
                "animal": str(world["animal"].id),
                "event_type": "cambio_estado",
                "applied_at": timezone.now().isoformat(),
                "health_status_after": "enfermo",
                "treatment_cost": "0",
                "responsible": str(world["admin"].id),
                "hours_worked": "0",
            },
            format="json",
        )
        assert res.status_code == 201, res.data
        assert res.data["health_status_before"] == "sano"
        world["animal"].refresh_from_db()
        assert world["animal"].health_status == "enfermo"
        world["client"].delete(f"{URL}{res.data['id']}/")
        world["animal"].refresh_from_db()
        assert world["animal"].health_status == "sano"

    def test_status_change_to_dead_goes_through_the_exit(self, world):
        res = world["client"].post(
            URL,
            {
                "animal": str(world["animal"].id),
                "event_type": "cambio_estado",
                "applied_at": timezone.now().isoformat(),
                "health_status_after": "fallecido",
                "treatment_cost": "0",
                "responsible": str(world["admin"].id),
                "hours_worked": "0",
            },
            format="json",
        )
        assert res.status_code == 400

    def test_treatment_discounts_its_medication(self, world):
        med = Supply.objects.create(
            tenant=world["tenant"],
            facility=world["facility"],
            name="Ivermectina",
            category="medicamento",
            quantity=Decimal("100"),
            unit="ml",
            unit_cost=Decimal("500"),
        )
        res = _post(
            world,
            event_type="tratamiento",
            vaccine_name="Ivermectina",
            dose_supply=str(med.id),
            dose="10",
        )
        assert res.status_code == 201, res.data
        med.refresh_from_db()
        assert med.quantity == Decimal("90")

    def test_treatment_without_a_picked_medication_moves_no_stock(self, world):
        med = Supply.objects.create(
            tenant=world["tenant"],
            facility=world["facility"],
            name="Ivermectina",
            category="medicamento",
            quantity=Decimal("100"),
            unit="ml",
            unit_cost=Decimal("500"),
        )
        res = _post(
            world,
            event_type="tratamiento",
            vaccine_name="Ivermectina",
            dose_supply=None,
            dose="10",
        )
        assert res.status_code == 201, res.data
        med.refresh_from_db()
        assert med.quantity == Decimal("100")
        assert not StockMovement.objects.filter(supply=med).exists()
        record = VaccineRecord.objects.get(pk=res.data["id"])
        assert record.dose_supply_id is None
        assert record.dose_quantity_used is None

    def test_review_cannot_discount_a_product(self, world):
        res = world["client"].post(
            URL,
            {
                "animal": str(world["animal"].id),
                "event_type": "revision",
                "applied_at": timezone.now().isoformat(),
                "findings": "Ok",
                "dose_supply": str(world["vaccine"].id),
                "treatment_cost": "0",
                "responsible": str(world["admin"].id),
                "hours_worked": "0",
            },
            format="json",
        )
        assert res.status_code == 400


class TestSupplyEquivalence:
    def test_content_and_unit_travel_together(self, world):
        res = world["client"].patch(
            f"/api/v1/inventory/supplies/{world['vaccine'].id}/",
            {"content_unit": ""},
            format="json",
        )
        assert res.status_code == 400


class TestLocationAt:
    def test_answers_the_place_of_the_day(self, world):
        animal = world["animal"]
        AnimalLocation.objects.create(
            tenant=world["tenant"],
            animal=animal,
            facility=world["other"],
            location="Potrero 9",
            since=TODAY - timedelta(days=10),
        )
        url = f"/api/v1/animals/{animal.id}/location-at/"
        old = world["client"].get(url, {"date": (TODAY - timedelta(days=20)).isoformat()})
        assert old.data["location"] == "Potrero 1"
        now = world["client"].get(url)
        assert now.data == {
            "date": TODAY.isoformat(),
            "facility": str(world["other"].id),
            "location": "Potrero 9",
        }


def test_hours_worked_saved_and_returned(world):
    res = world["client"].post(
        URL,
        {
            "event_type": "revision",
            "animal": str(world["animal"].id),
            "applied_at": timezone.now().isoformat(),
            "findings": "Revisión general",
            "treatment_cost": "0",
            "responsible": str(world["admin"].id),
            "hours_worked": "2.50",
        },
        format="json",
    )
    assert res.status_code == 201, res.data
    assert Decimal(res.data["hours_worked"]) == Decimal("2.50")
    record = VaccineRecord.objects.get(id=res.data["id"])
    assert record.hours_worked == Decimal("2.50")


class TestResponsibleMustBeAVet:
    """The responsible of a health event has the job title Veterinario."""

    def _user(self, w, position):
        return User.objects.create_user(
            email=f"{position or 'none'}-{VaccineRecord.objects.count()}@ev.com",
            password="pass1234",
            tenant=w["tenant"],
            role=User.Role.OPERATOR,
            position=position,
        )

    @pytest.mark.parametrize("position", ["", "Operario", "Veterinaria auxiliar"])
    def test_a_responsible_who_is_not_a_vet_is_refused(self, world, position):
        user = self._user(world, position)

        res = _post(world, responsible=str(user.id))

        assert res.status_code == 400
        assert res.data["errors"]["responsible"] == [
            "El responsable debe tener el cargo Veterinario."
        ]
        assert not VaccineRecord.objects.filter(responsible=user).exists()

    def test_the_position_is_compared_trimmed_and_case_insensitive(self, world):
        user = self._user(world, "  VETERINARIO ")

        res = _post(world, responsible=str(user.id))

        assert res.status_code == 201, res.data
        assert VaccineRecord.objects.get(id=res.data["id"]).responsible == user

    def test_an_old_record_with_a_non_vet_responsible_still_saves(self, world):
        res = _post(world)
        assert res.status_code == 201, res.data
        record = VaccineRecord.objects.get(id=res.data["id"])
        non_vet = self._user(world, "Operario")
        VaccineRecord.objects.filter(pk=record.pk).update(responsible=non_vet)

        edit = world["client"].patch(
            f"{URL}{record.pk}/",
            {"notes": "Revisado", "responsible": str(non_vet.id)},
            format="json",
        )

        assert edit.status_code == 200, edit.data
        record.refresh_from_db()
        assert record.notes == "Revisado"
        assert record.responsible == non_vet

    def test_changing_the_responsible_to_a_non_vet_is_refused(self, world):
        res = _post(world)
        assert res.status_code == 201, res.data
        non_vet = self._user(world, "Operario")

        edit = world["client"].patch(
            f"{URL}{res.data['id']}/", {"responsible": str(non_vet.id)}, format="json"
        )

        assert edit.status_code == 400
        assert "responsible" in edit.data["errors"]

    def test_the_import_refuses_a_non_vet_responsible(self, world):
        non_vet = self._user(world, "Operario")
        row = {**_body(world, responsible=str(non_vet.id)), "applied_at": "2026-01-10"}

        res = world["client"].post(f"{URL}import/", {"records": [row]}, format="json")

        assert res.status_code == 400
        assert "responsible" in res.data["errors"][0]["fields"]
        assert not VaccineRecord.objects.filter(responsible=non_vet).exists()

    def test_the_sync_push_refuses_a_non_vet_responsible(self, world):
        import uuid

        non_vet = self._user(world, "Operario")
        record_id = str(uuid.uuid4())
        body = {**_body(world, responsible=str(non_vet.id)), "id": record_id}

        res = world["client"].post("/api/v1/sync/", {"vaccine_records": [body]}, format="json")

        assert res.status_code in (200, 207), res.data
        assert record_id not in res.data["accepted"]
        assert not VaccineRecord.objects.filter(pk=record_id).exists()
