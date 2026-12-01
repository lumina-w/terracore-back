from datetime import date

import pytest

from animals.models import Animal, format_animal_age


def test_format_animal_age_years_months_weeks_days():
    assert format_animal_age(date(2023, 5, 1), today=date(2026, 5, 1)) == "3 años"
    assert format_animal_age(date(2023, 5, 1), today=date(2026, 5, 2)) == "3 años, 1 día"
    assert format_animal_age(date(2026, 1, 10), today=date(2026, 5, 12)) == "4 meses, 2 días"
    assert format_animal_age(date(2026, 5, 1), today=date(2026, 5, 13)) == "1 semana, 5 días"
    assert format_animal_age(date(2026, 5, 13), today=date(2026, 5, 13)) == "0 días"
    assert format_animal_age(date(2024, 1, 31), today=date(2024, 3, 1)) == "1 mes, 1 día"
    assert (
        format_animal_age(date(2023, 2, 10), today=date(2026, 5, 25))
        == "3 años, 3 meses, 2 semanas, 1 día"
    )


@pytest.mark.django_db
def test_animal_saves_and_serializes_age(auth_client, users):
    admin = users[0]
    animal = Animal.objects.create(
        tenant=admin.tenant,
        code="BOV-AGE-1",
        name="Luna",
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
    )
    expected = format_animal_age(date(2024, 1, 1))
    assert animal.age == expected

    res = auth_client(admin).get(f"/api/v1/animals/{animal.pk}/")
    assert res.status_code == 200
    assert res.data["age"] == expected
