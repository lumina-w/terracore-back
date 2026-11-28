"""Origin of a production batch, its stock (exits, adjustments, sales, void),
the applied supply cost and the shared catalog of places of a facility."""

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal, AnimalLocation
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, Location
from finance.ledger import available_quantity
from inventory.models import StockMovement, Supply
from production.models import BatchMovement, ProductionBatch

pytestmark = pytest.mark.no_default_origin

BATCHES = "/api/v1/production/batches/"
MOVEMENTS = "/api/v1/production/movements/"
LOCATIONS = "/api/v1/facilities/locations/"


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="Rancho Alto", plan="semilla")
    admin = User.objects.create_user(
        email="admin@rancho.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    facility = Facility.objects.create(tenant=tenant, name="Finca El Rancho Alto")
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "facility": facility, "client": client}


def _animal(farm, code, **extra):
    fields = {
        "tenant": farm["tenant"],
        "facility": farm["facility"],
        "code": code,
        "name": code,
        "type": "avicola",
        "species": "Gallina",
        "breed": "Criolla",
        "sex": "hembra",
        "birth_date": "2025-01-01",
        "acquired_at": "2025-01-01",
        "weight_kg": "2",
        "purchase_price": "0",
        "location": "Gallinero 2",
        "purposes": ["huevos_consumo"],
    }
    fields.update(extra)
    return Animal.objects.create(**fields)


def _eggs(farm, animals, **extra):
    body = {
        "name": "Lote 1",
        "date": "2026-05-03",
        "product_type": "huevos",
        "product": "Huevo de gallina",
        "location": "Gallinero 2",
        "animals": [str(a.pk) for a in animals],
        "quantity": "120",
        "unit": "unidades",
        "facility": str(farm["facility"].pk),
    }
    body.update(extra)
    return farm["client"].post(BATCHES, body, format="json")


class TestLivestockOrigin:
    def test_hens_of_the_coop_produce_eggs(self, farm):
        hens = [_animal(farm, "AVI-001"), _animal(farm, "AVI-002")]
        resp = _eggs(farm, hens)
        assert resp.status_code == 201, resp.data
        assert resp.data["batch_code"] == "HUE-001"
        assert resp.data["branch"] == "pecuaria"
        assert resp.data["status"] == "disponible"
        assert set(resp.data["animals"]) == {h.pk for h in hens}

    def test_a_livestock_batch_needs_an_animal(self, farm):
        resp = _eggs(farm, [])
        assert resp.status_code == 400
        assert "animals" in resp.data["errors"]

    @pytest.mark.parametrize(
        "extra",
        [
            {"sex": "macho"},
            {"species": "Codorniz"},
            {"purposes": ["reproduccion"]},
            {"type": "bovino", "species": ""},
        ],
    )
    def test_an_incompatible_animal_is_refused(self, farm, extra):
        resp = _eggs(farm, [_animal(farm, "AVI-009", **extra)])
        assert resp.status_code == 400
        assert "animals" in resp.data["errors"]

    def test_an_animal_with_no_purpose_marked_is_not_excluded(self, farm):
        resp = _eggs(farm, [_animal(farm, "AVI-003", purposes=[])])
        assert resp.status_code == 201, resp.data

    def test_the_animal_has_to_be_in_the_location_that_day(self, farm):
        hen = _animal(farm, "AVI-004")
        resp = _eggs(farm, [hen], location="Gallinero 1")
        assert resp.status_code == 400
        assert "Gallinero 2" in str(resp.data["errors"]["animals"])

    def test_a_move_after_the_batch_keeps_the_place_it_had(self, farm):
        hen = _animal(farm, "AVI-005")
        AnimalLocation.objects.filter(animal=hen).update(since="2025-01-01")
        hen.location = "Gallinero 1"
        hen.save()
        AnimalLocation.objects.filter(animal=hen, location="Gallinero 1").update(since="2026-06-01")
        assert _eggs(farm, [hen]).status_code == 201

    def test_an_animal_not_yet_in_the_herd_is_refused(self, farm):
        hen = _animal(farm, "AVI-006", acquired_at="2026-06-01")
        assert _eggs(farm, [hen]).status_code == 400

    def test_bee_products_need_no_animal(self, farm):
        resp = farm["client"].post(
            BATCHES,
            {
                "name": "Cosecha de miel",
                "date": "2026-05-03",
                "product_type": "apicolas",
                "product": "Miel",
                "location": "Apiario",
                "quantity": "12",
                "unit": "kg",
                "facility": str(farm["facility"].pk),
            },
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["batch_code"] == "API-001"

    def test_an_old_type_still_syncs_as_the_new_one(self, farm):
        resp = _eggs(farm, [_animal(farm, "AVI-007")], product_type="huevo", product="")
        assert resp.status_code == 201, resp.data
        assert resp.data["product_type"] == "huevos"


class TestCropOrigin:
    def _crop(self, farm, **extra):
        fields = {
            "tenant": farm["tenant"],
            "facility": farm["facility"],
            "code": "BEB-001",
            "type": "bebidas",
            "name": "Café",
            "variety": "Castillo",
            "location": "Ladera norte",
            "area_hectares": Decimal("2.00"),
            "planting_date": "2025-01-01",
        }
        fields.update(extra)
        return Crop.objects.create(**fields)

    def _coffee(self, farm, crop, **extra):
        body = {
            "name": "Cosecha ladera norte",
            "date": "2026-05-03",
            "product_type": "cafe_cacao",
            "product": "Café pergamino seco",
            "crop": str(crop.pk),
            "quantity": "240",
            "unit": "kg",
            "facility": str(farm["facility"].pk),
        }
        body.update(extra)
        return farm["client"].post(BATCHES, body, format="json")

    def test_the_cycle_brings_its_location(self, farm):
        resp = self._coffee(farm, self._crop(farm), area_hectares="1.50")
        assert resp.status_code == 201, resp.data
        assert resp.data["branch"] == "agricola"
        assert resp.data["location"] == "Ladera norte"
        assert resp.data["batch_code"] == "CAF-001"

    def test_one_cycle_feeds_several_batches(self, farm):
        crop = self._crop(farm)
        assert self._coffee(farm, crop, quantity="120").status_code == 201
        assert self._coffee(farm, crop, quantity="180").status_code == 201
        assert ProductionBatch.objects.filter(crop=crop).count() == 2

    def test_the_cycle_has_to_yield_the_type(self, farm):
        resp = self._coffee(farm, self._crop(farm, type="cereales"))
        assert resp.status_code == 400
        assert "crop" in resp.data["errors"]

    def test_the_harvested_area_fits_in_the_planted_one(self, farm):
        resp = self._coffee(farm, self._crop(farm), area_hectares="3.00")
        assert resp.status_code == 400
        assert "area_hectares" in resp.data["errors"]

    def test_a_crop_batch_cannot_name_animals(self, farm):
        hen = _animal(farm, "AVI-008")
        resp = self._coffee(farm, self._crop(farm), animals=[str(hen.pk)])
        assert resp.status_code == 400


class TestStock:
    def _batch(self, farm):
        resp = _eggs(farm, [_animal(farm, "AVI-010")])
        assert resp.status_code == 201, resp.data
        return ProductionBatch.objects.get(pk=resp.data["id"])

    def _exit(self, farm, batch, quantity, reason="perdida", **extra):
        body = {
            "batch": str(batch.pk),
            "kind": "salida",
            "reason": reason,
            "quantity": str(quantity),
            "date": "2026-05-04",
        }
        body.update(extra)
        return farm["client"].post(MOVEMENTS, body, format="json")

    def test_exits_reduce_what_is_left_and_the_last_one_runs_it_out(self, farm):
        batch = self._batch(farm)
        assert self._exit(farm, batch, 5).status_code == 201
        assert self._exit(farm, batch, 15, reason="consumo_interno").status_code == 201
        batch.refresh_from_db()
        assert available_quantity(batch) == Decimal("100")
        assert batch.status == "disponible"
        assert self._exit(farm, batch, 100, reason="donacion").status_code == 201
        batch.refresh_from_db()
        assert batch.status == "agotado"

    def test_an_exit_cannot_take_more_than_is_left(self, farm):
        batch = self._batch(farm)
        resp = self._exit(farm, batch, 121)
        assert resp.status_code == 400
        assert "quantity" in resp.data["errors"]

    def test_other_needs_its_reason(self, farm):
        batch = self._batch(farm)
        assert self._exit(farm, batch, 1, reason="otro").status_code == 400
        assert self._exit(farm, batch, 1, reason="otro", reason_detail="Muestra").status_code == 201

    def test_an_adjustment_corrects_the_balance_and_keeps_why(self, farm):
        batch = self._batch(farm)
        resp = farm["client"].post(
            MOVEMENTS,
            {
                "batch": str(batch.pk),
                "kind": "ajuste",
                "reason": "otro",
                "reason_detail": "Se contaron 118",
                "quantity": "-2",
                "date": "2026-05-04",
            },
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["reason"] == "correccion"
        assert available_quantity(batch) == Decimal("118")

    def test_deleting_an_exit_gives_the_quantity_back(self, farm):
        batch = self._batch(farm)
        exit_id = self._exit(farm, batch, 120).data["id"]
        batch.refresh_from_db()
        assert batch.status == "agotado"
        assert farm["client"].delete(f"{MOVEMENTS}{exit_id}/").status_code == 204
        batch.refresh_from_db()
        assert batch.status == "disponible"

    def _adjust(self, farm, batch, quantity):
        return farm["client"].post(
            MOVEMENTS,
            {
                "batch": str(batch.pk),
                "kind": "ajuste",
                "reason_detail": "Conteo físico",
                "quantity": str(quantity),
                "date": "2026-05-04",
            },
            format="json",
        )

    def test_an_adjustment_does_not_need_a_reason(self, farm):
        resp = self._adjust(farm, self._batch(farm), 3)
        assert resp.status_code == 201, resp.data
        assert resp.data["reason"] == "correccion"

    def test_an_exit_still_needs_its_reason(self, farm):
        batch = self._batch(farm)
        resp = farm["client"].post(
            MOVEMENTS,
            {"batch": str(batch.pk), "kind": "salida", "quantity": "1", "date": "2026-05-04"},
            format="json",
        )
        assert resp.status_code == 400
        assert "reason" in resp.data["errors"]

    def test_a_used_positive_adjustment_cannot_be_deleted(self, farm):
        batch = self._batch(farm)
        adjustment = self._adjust(farm, batch, 10).data["id"]
        assert self._exit(farm, batch, 130).status_code == 201

        resp = farm["client"].delete(f"{MOVEMENTS}{adjustment}/")

        assert resp.status_code == 400
        assert "ajuste" in resp.data["detail"]
        assert BatchMovement.objects.get(pk=adjustment).deleted_at is None
        batch.refresh_from_db()
        assert available_quantity(batch) == 0

    def test_an_unused_positive_adjustment_can_be_deleted(self, farm):
        batch = self._batch(farm)
        adjustment = self._adjust(farm, batch, 10).data["id"]
        assert self._exit(farm, batch, 120).status_code == 201

        assert farm["client"].delete(f"{MOVEMENTS}{adjustment}/").status_code == 204
        batch.refresh_from_db()
        assert available_quantity(batch) == 0
        assert batch.status == "agotado"

    def test_a_negative_adjustment_can_always_be_deleted(self, farm):
        batch = self._batch(farm)
        adjustment = self._adjust(farm, batch, -20).data["id"]
        assert self._exit(farm, batch, 100).status_code == 201

        assert farm["client"].delete(f"{MOVEMENTS}{adjustment}/").status_code == 204
        batch.refresh_from_db()
        assert available_quantity(batch) == Decimal("20")

    def test_sync_refuses_deleting_a_used_positive_adjustment(self, farm):
        batch = self._batch(farm)
        adjustment = BatchMovement.objects.get(pk=self._adjust(farm, batch, 10).data["id"])
        assert self._exit(farm, batch, 130).status_code == 201

        resp = farm["client"].post(
            "/api/v1/sync/",
            {
                "batch_movements": [
                    {
                        "id": str(adjustment.pk),
                        "version": adjustment.version,
                        "deleted_at": "2026-05-05T12:00:00Z",
                    }
                ]
            },
            format="json",
        )

        assert resp.status_code == 200, resp.content
        rejected = resp.json()["rejected"]
        assert [r["id"] for r in rejected] == [str(adjustment.pk)]
        assert "ajuste" in rejected[0]["detail"]
        adjustment.refresh_from_db()
        assert adjustment.deleted_at is None

    def test_the_batch_quantity_cannot_go_below_what_was_used(self, farm):
        batch = self._batch(farm)
        assert self._exit(farm, batch, 100).status_code == 201

        too_low = farm["client"].patch(f"{BATCHES}{batch.pk}/", {"quantity": "90"}, format="json")
        assert too_low.status_code == 400
        assert "quantity" in too_low.data["errors"]

        exact = farm["client"].patch(f"{BATCHES}{batch.pk}/", {"quantity": "100"}, format="json")
        assert exact.status_code == 200, exact.data
        batch.refresh_from_db()
        assert batch.status == "agotado"

    def test_a_sale_counts_with_the_exits(self, farm):
        from finance.models import Sale

        batch = self._batch(farm)
        self._exit(farm, batch, 5)
        Sale.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            batch=batch,
            date="2026-05-04",
            product="Huevo de gallina",
            quantity=Decimal("115"),
            unit_price=Decimal("500"),
            total=Decimal("57500"),
        )
        batch.refresh_from_db()
        assert available_quantity(batch) == 0
        assert batch.status == "agotado"

    def test_voiding_returns_the_supplies_and_keeps_the_record(self, farm):
        supply = Supply.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            name="Alimento",
            category="alimento",
            quantity=Decimal("50"),
            unit="kg",
            unit_cost=Decimal("3000"),
        )
        resp = _eggs(
            farm,
            [_animal(farm, "AVI-011")],
            supplies_used=[
                {"name": "Alimento", "quantity": 12, "unit": "kg", "supply_id": str(supply.pk)}
            ],
        )
        batch_id = resp.data["id"]
        supply.refresh_from_db()
        assert supply.quantity == Decimal("38")
        resp = farm["client"].post(f"{BATCHES}{batch_id}/void/", {"reason": "Duplicado"})
        assert resp.status_code == 200, resp.data
        assert resp.data["status"] == "anulado"
        assert resp.data["void_reason"] == "Duplicado"
        supply.refresh_from_db()
        assert supply.quantity == Decimal("50")
        # Still there for traceability, and nothing moves it again.
        assert farm["client"].patch(f"{BATCHES}{batch_id}/", {"notes": "x"}).status_code == 400
        assert farm["client"].delete(f"{BATCHES}{batch_id}/").status_code == 204
        supply.refresh_from_db()
        assert supply.quantity == Decimal("50")

    def test_voiding_deletes_its_sales_expenses_and_their_payments(self, farm):
        from finance.models import Expense, Payment, Sale

        batch = self._batch(farm)
        sale = Sale.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            batch=batch,
            date="2026-05-04",
            product="Huevo",
            quantity=Decimal("10"),
            unit_price=Decimal("500"),
            total=Decimal("5000"),
        )
        expense = Expense.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            batch=batch,
            date="2026-05-04",
            category="otros",
            description="Empaque",
            amount=Decimal("2000"),
        )
        collected = Payment.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            sale=sale,
            direction="cobro",
            date="2026-05-04",
            amount=Decimal("1000"),
        )
        paid = Payment.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            expense=expense,
            direction="pago",
            date="2026-05-04",
            amount=Decimal("2000"),
        )
        other = Sale.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            date="2026-05-04",
            product="Otro",
            quantity=Decimal("1"),
            unit_price=Decimal("1"),
            total=Decimal("1"),
        )

        resp = farm["client"].post(f"{BATCHES}{batch.pk}/void/", {"reason": "Duplicado"})

        assert resp.status_code == 200, resp.data
        assert resp.data["status"] == "anulado"
        for record in (sale, expense, collected, paid):
            record.refresh_from_db()
            assert record.deleted_at is not None
        other.refresh_from_db()
        assert other.deleted_at is None

    def test_only_an_admin_can_void_a_batch(self, farm):
        batch = self._batch(farm)
        operator = User.objects.create_user(
            email="operario@rancho.co",
            password="pass1234",
            tenant=farm["tenant"],
            role=User.Role.OPERATOR,
        )
        client = APIClient()
        token = CustomTokenObtainPairSerializer.get_token(operator)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
        resp = client.post(f"{BATCHES}{batch.pk}/void/", {"reason": "Duplicado"})
        assert resp.status_code == 403, resp.data
        batch.refresh_from_db()
        assert batch.voided_at is None


class TestAppliedSupplyCost:
    def test_the_batch_keeps_the_cost_of_the_day_it_consumed(self, farm):
        from finance.services import compute_lote_cost

        supply = Supply.objects.create(
            tenant=farm["tenant"],
            facility=farm["facility"],
            name="Alimento",
            category="alimento",
            quantity=Decimal("100"),
            unit="kg",
            unit_cost=Decimal("3000"),
        )
        resp = _eggs(
            farm,
            [_animal(farm, "AVI-020")],
            cost="9000",
            supplies_used=[
                {"name": "Alimento", "quantity": 12, "unit": "kg", "supply_id": str(supply.pk)}
            ],
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["supplies_used"][0]["unit_cost"] == 3000.0
        movement = StockMovement.objects.get(batch_id=resp.data["id"])
        assert movement.applied_unit_cost == Decimal("3000")
        # The supplier raises the price: the batch keeps 36.000 + 9.000 = 45.000.
        supply.unit_cost = Decimal("3500")
        supply.save()
        batch = ProductionBatch.objects.get(pk=resp.data["id"])
        cost = compute_lote_cost(batch)
        assert cost["supplies_cost"] == Decimal("36000")
        assert cost["total_cost"] == Decimal("45000")


class TestLocations:
    def test_renaming_a_place_renames_it_everywhere(self, farm):
        hen = _animal(farm, "AVI-030")
        _eggs(farm, [hen])
        resp = farm["client"].post(
            LOCATIONS, {"facility": str(farm["facility"].pk), "name": "Gallinero 2"}
        )
        assert resp.status_code == 201, resp.data
        history = AnimalLocation.objects.filter(animal=hen).count()
        resp = farm["client"].patch(f"{LOCATIONS}{resp.data['id']}/", {"name": "Gallinero Norte"})
        assert resp.status_code == 200, resp.data
        hen.refresh_from_db()
        assert hen.location == "Gallinero Norte"
        assert ProductionBatch.objects.get().location == "Gallinero Norte"
        # The rename is not a move.
        assert AnimalLocation.objects.filter(animal=hen).count() == history

    def test_a_name_is_unique_per_facility(self, farm):
        body = {"facility": str(farm["facility"].pk), "name": "Potrero 1"}
        assert farm["client"].post(LOCATIONS, body).status_code == 201
        resp = farm["client"].post(LOCATIONS, {**body, "name": "potrero 1"})
        assert resp.status_code == 400
        assert Location.objects.count() == 1

    def test_movements_and_locations_travel_by_sync(self, farm):
        resp = farm["client"].get("/api/v1/sync/")
        assert "locations" in resp.data
        assert "batch_movements" in resp.data
        assert BatchMovement.objects.count() == 0


class TestAnimalFields:
    def _payload(self, farm, code, **extra):
        body = {
            "code": code,
            "name": code,
            "type": "bovino",
            "breed": "Holstein",
            "sex": "hembra",
            "birth_date": "2024-01-01",
            "weight_kg": "300",
            "location": "Potrero 1",
            "facility": str(farm["facility"].pk),
            "purchase_price": "0",
            "acquired_at": "2024-01-01",
        }
        body.update(extra)
        return farm["client"].post("/api/v1/animals/", body, format="json")

    def test_purposes_and_a_birth_with_its_mother(self, farm):
        cow = self._payload(farm, "BOV-001", purposes=["leche", "reproduccion", "leche"])
        assert cow.status_code == 201, cow.data
        assert cow.data["purposes"] == ["leche", "reproduccion"]
        calf = self._payload(
            farm,
            "BOV-002",
            birth_date="2026-03-01",
            acquired_at="2026-03-01",
            mother=cow.data["id"],
        )
        assert calf.status_code == 201, calf.data
        assert str(Animal.objects.get(pk=calf.data["id"]).mother_id) == str(cow.data["id"])

    def test_the_mother_is_a_female_born_before(self, farm):
        bull = self._payload(farm, "BOV-003", sex="macho")
        resp = self._payload(farm, "BOV-004", birth_date="2026-03-01", mother=bull.data["id"])
        assert resp.status_code == 400
        assert "mother" in resp.data["errors"]

    def test_an_unknown_purpose_is_refused(self, farm):
        assert self._payload(farm, "BOV-005", purposes=["volar"]).status_code == 400

    def test_a_cow_only_for_breeding_does_not_give_milk(self, farm):
        cow = Animal.objects.get(
            pk=self._payload(farm, "BOV-006", purposes=["reproduccion"]).data["id"]
        )
        resp = farm["client"].post(
            BATCHES,
            {
                "name": "Ordeño",
                "date": "2026-05-03",
                "product_type": "leche",
                "product": "Leche cruda de vaca",
                "location": "Potrero 1",
                "animals": [str(cow.pk)],
                "quantity": "20",
                "unit": "L",
                "facility": str(farm["facility"].pk),
            },
            format="json",
        )
        assert resp.status_code == 400


class TestAnimalListFilters:
    def test_species_purpose_and_mother_filter_the_list(self, farm):
        hen = _animal(farm, "AVI-100", purposes=["huevos_consumo", "reproduccion"])
        _animal(farm, "AVI-101", species="Codorniz", purposes=["carne"])
        chick = _animal(farm, "AVI-102", mother=hen, birth_date="2026-01-01")
        c = farm["client"]

        def codes(query):
            return {r["code"] for r in c.get(f"/api/v1/animals/?{query}").data}

        assert codes("species=gallina") == {"AVI-100", "AVI-102"}
        assert codes("purpose=reproduccion") == {"AVI-100"}
        assert codes("purpose=carne&purpose=reproduccion") == {"AVI-100", "AVI-101"}
        assert codes("mother=AVI-100") == {chick.code}
        assert c.get("/api/v1/animals/?ordering=-mother__code").status_code == 200
        assert c.get("/api/v1/animals/?ordering=-mother__name").status_code == 200
