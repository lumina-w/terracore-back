"""Crop list filters and CSV import error messages not reached by test_crops.py."""

from datetime import date
from decimal import Decimal

import pytest

from crops.models import Crop

pytestmark = pytest.mark.django_db

CROPS_URL = "/api/v1/crops/"
IMPORT_URL = f"{CROPS_URL}import/"


def _crop(tenant, code, **kwargs):
    defaults = {
        "type": "bebidas",
        "variety": "Castillo",
        "area_hectares": Decimal("2"),
        "planting_date": date(2024, 1, 10),
        "planting_cost": Decimal("0"),
        "maintenance_cost": Decimal("0"),
    }
    defaults.update(kwargs)
    return Crop.objects.create(tenant=tenant, code=code, **defaults)


@pytest.fixture
def farm(users):
    admin, operator, readonly = users
    tenant = admin.tenant
    _crop(tenant, "C-1", planting_date=date(2023, 5, 1), area_hectares=Decimal("1"))
    _crop(tenant, "C-2", type="cacao", status="cosechado", planting_date=date(2024, 6, 1))
    _crop(tenant, "C-3", type="maiz", status="perdido", area_hectares=Decimal("8"))
    return {"tenant": tenant, "admin": admin}


def _codes(response):
    assert response.status_code == 200, response.data
    return sorted(c["code"] for c in response.data)


class TestFilters:
    def test_status_multi_value(self, farm, auth_client):
        response = auth_client(farm["admin"]).get(f"{CROPS_URL}?status=cosechado&status=perdido")
        assert _codes(response) == ["C-2", "C-3"]

    def test_planting_date_range(self, farm, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(CROPS_URL, {"planting_date_min": "2024-03-01"})) == ["C-2"]
        assert _codes(client.get(CROPS_URL, {"planting_date_max": "2023-12-31"})) == ["C-1"]

    def test_ordering(self, farm, auth_client):
        response = auth_client(farm["admin"]).get(CROPS_URL, {"ordering": "-area_hectares"})
        assert response.status_code == 200
        assert [c["code"] for c in response.data][0] == "C-3"

    @pytest.mark.parametrize(
        "param,value,message",
        [
            ("status", "marchito", "Estado inválido"),
            ("planting_date_min", "ayer", "planting_date_min debe tener formato YYYY-MM-DD."),
            ("planting_date_max", "2024-13-40", "planting_date_max debe tener formato YYYY-MM-DD."),
            ("ordering", "tenant", "Ordenamiento inválido."),
        ],
    )
    def test_invalid_values_are_400_with_detail(self, farm, auth_client, param, value, message):
        response = auth_client(farm["admin"]).get(CROPS_URL, {param: value})
        assert response.status_code == 400
        assert message in response.data["detail"]


def _row(code="IMP-1", **overrides):
    row = {
        "code": code,
        "type": "bebidas",
        "variety": "Castillo",
        "area_hectares": "1.5",
        "planting_date": "2024-02-01",
        "planting_cost": "100",
        "maintenance_cost": "50",
        "status": "activo",
    }
    row.update(overrides)
    return row


class TestImportErrorMessages:
    def _fields(self, client, row):
        response = client.post(IMPORT_URL, {"records": [row]}, format="json")
        assert response.status_code == 400
        assert not Crop.objects.filter(code=row.get("code")).exists()
        return response.data["errors"][0]["fields"]

    def test_invalid_type_lists_the_accepted_labels(self, farm, auth_client):
        fields = self._fields(auth_client(farm["admin"]), _row(type="trigo"))
        assert fields["type"][0].startswith("'trigo' no es válido para 'Tipo'")
        assert "Cultivos para bebidas" in fields["type"][0]

    def test_planting_date_messages(self, farm, auth_client):
        client = auth_client(farm["admin"])
        assert self._fields(client, _row(planting_date=""))["planting_date"] == [
            "Campo 'Fecha de siembra' es requerido"
        ]
        assert self._fields(client, _row(planting_date="01/02/2024"))["planting_date"] == [
            "Campo 'Fecha de siembra': '01/02/2024' no es una fecha válida (formato: YYYY-MM-DD)"
        ]

    def test_blank_code_is_required(self, farm, auth_client):
        fields = self._fields(auth_client(farm["admin"]), _row(code=""))
        assert fields["code"] == ["Campo 'Código' es requerido"]

    def test_number_messages(self, farm, auth_client):
        client = auth_client(farm["admin"])
        assert self._fields(client, _row(area_hectares=""))["area_hectares"] == [
            "Campo 'Superficie (ha)' es requerido"
        ]
        assert self._fields(client, _row(area_hectares="mucha"))["area_hectares"] == [
            "Campo 'Superficie (ha)': 'mucha' no es un número decimal válido"
        ]

    def test_wrong_type_on_text_field(self, farm, auth_client):
        fields = self._fields(auth_client(farm["admin"]), _row(variety=["x"]))
        assert fields["variety"] == ["Campo 'Variedad': tipo de dato incorrecto"]

    def test_other_validator_messages_pass_through(self, farm, auth_client):
        fields = self._fields(auth_client(farm["admin"]), _row(code="X" * 60))
        assert fields["code"][0].startswith("Campo 'Código': ")
        assert "50" in fields["code"][0]


def test_crop_string_shows_code_and_type_label(farm):
    crop = Crop.objects.get(code="C-1")
    assert str(crop).startswith("C-1")
    assert str(crop).endswith("Cultivos para bebidas")
