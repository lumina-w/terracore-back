from datetime import date

import pytest

from animals.models import Animal


def _make_animal(tenant, code="BOV-IMM-1", name="Lola", mother=None):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=name,
        type=Animal.Type.BOVINO,
        breed="Holstein",
        sex=Animal.Sex.HEMBRA,
        purposes=[Animal.Purpose.LECHE],
        birth_date=date(2024, 1, 1),
        weight_kg="400.00",
        health_status=Animal.HealthStatus.SANO,
        location="Potrero 1",
        purchase_price="2000000.00",
        acquired_at=date(2024, 2, 1),
        mother=mother,
    )


@pytest.mark.django_db
def test_operator_cannot_change_immutable_animal_fields(auth_client, users):
    admin, operator = users[0], users[1]
    mom = _make_animal(admin.tenant, code="BOV-MOM-1", name="Vaca Madre")
    mom.birth_date = date(2020, 1, 1)
    mom.save(update_fields=["birth_date"])
    calf = _make_animal(admin.tenant, code="BOV-IMM-1", name="Lola", mother=mom)

    client = auth_client(operator)

    # Operational edits (including resending unchanged immutable fields) succeed.
    ok = client.patch(
        f"/api/v1/animals/{calf.pk}/",
        {"weight_kg": "425.00", "breed": "Holstein", "purchase_price": "2000000.00"},
        format="json",
    )
    assert ok.status_code == 200

    # Changing immutable fields as operator is rejected.
    bad = client.patch(
        f"/api/v1/animals/{calf.pk}/",
        {
            "breed": "Brahman",
            "sex": Animal.Sex.MACHO,
            "birth_date": "2023-06-01",
            "purchase_price": "3500000.00",
            "acquired_at": "2024-03-01",
            "mother": None,
        },
        format="json",
    )
    assert bad.status_code == 400
    for field in ("breed", "sex", "birth_date", "purchase_price", "acquired_at", "mother"):
        assert field in bad.data["errors"]


@pytest.mark.django_db
def test_operator_can_set_mother_once_and_admin_can_always_edit(auth_client, users):
    admin, operator = users[0], users[1]
    mom = _make_animal(admin.tenant, code="BOV-MOM-2", name="Madre 2")
    mom.birth_date = date(2020, 1, 1)
    mom.save(update_fields=["birth_date"])
    calf = _make_animal(admin.tenant, code="BOV-IMM-2", name="Cría", mother=None)

    op_client = auth_client(operator)
    # Operator can register mother when it was not yet set.
    first = op_client.patch(
        f"/api/v1/animals/{calf.pk}/",
        {"mother": str(mom.pk)},
        format="json",
    )
    assert first.status_code == 200

    # Once set, operator cannot clear or change it.
    second = op_client.patch(
        f"/api/v1/animals/{calf.pk}/",
        {"mother": None},
        format="json",
    )
    assert second.status_code == 400
    assert "mother" in second.data["errors"]

    # Admin can still correct immutable fields.
    admin_res = auth_client(admin).patch(
        f"/api/v1/animals/{calf.pk}/",
        {"breed": "Jersey", "purchase_price": "2200000.00", "mother": None},
        format="json",
    )
    assert admin_res.status_code == 200
    calf.refresh_from_db()
    assert calf.breed == "Jersey"
    assert calf.mother is None
