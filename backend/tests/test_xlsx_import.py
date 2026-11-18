"""Importación desde Excel (.xlsx): mismo contrato que `records` en JSON."""

import io
import zipfile
from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core import spreadsheet
from core.models import Tenant
from crops.models import Crop
from health.models import VaccineRecord
from inventory.models import Supply

ANIMALS_URL = "/api/v1/animals/import/"
CROPS_URL = "/api/v1/crops/import/"
VACCINES_URL = "/api/v1/health/vaccines/import/"
SUPPLIES_URL = "/api/v1/inventory/supplies/import/"

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FincaExcel", plan="profesional")
    admin = User.objects.create_user(
        email="admin@excel.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    return tenant, admin


# Columnas obligatorias al crear que estos tests no quieren repetir en cada fila: se
# añaden al final cuando el encabezado no las trae (se reconoce el módulo por una
# columna propia).
_DEFAULT_COLUMNS = {
    "birth_date": {"acquired_at": date(2023, 1, 1), "purposes": "reproduccion"},
    "planting_date": {"planting_cost": 0, "maintenance_cost": 0},
    "vaccine_name": {"treatment_cost": 0, "dose": 1, "unit": "ml", "result": "exitoso"},
    "category": {
        "unit_cost": 0,
        "quantity": 1,
        "min_quantity": 0,
        "supplier": "",
        "last_purchase": date(2026, 1, 1),
    },
}


def _with_defaults(rows):
    if not rows:
        return rows
    header = list(rows[0])
    extra = {}
    for marker, columns in _DEFAULT_COLUMNS.items():
        if marker in header:
            extra = {k: v for k, v in columns.items() if k not in header}
    if not extra:
        return rows
    return [[*header, *extra]] + [
        [*row, *extra.values()] if any(v is not None for v in row) else row for row in rows[1:]
    ]


def _xlsx(rows, name="datos.xlsx"):
    wb = Workbook()
    ws = wb.active
    for row in _with_defaults(rows):
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=XLSX_TYPE)


def _post(user, url, upload):
    return _client(user).post(url, {"file": upload}, format="multipart")


ANIMAL_HEADER = ["code", "name", "type", "breed", "birth_date", "weight_kg", "health_status", "sex"]
ANIMAL_ROW = ["XL-1", "Lola", "bovino", "Holstein", date(2021, 3, 10), 450.5, "sano", "hembra"]


# ── Contrato: igual que JSON ──────────────────────────────────────────────────


def test_xlsx_creates_animals_like_the_json_import(tenant_admin):
    tenant, admin = tenant_admin
    upload = _xlsx(
        [
            [*ANIMAL_HEADER, "location", "purchase_price"],
            [*ANIMAL_ROW, "Establo", 1500000],
            [
                "XL-2",
                "Pepa",
                "porcino",
                "Duroc",
                date(2022, 1, 5),
                120,
                "sano",
                "macho",
                "Corral",
                800000,
            ],
        ]
    )

    response = _post(admin, ANIMALS_URL, upload)

    assert response.status_code == 201, response.data
    assert response.data["status"] == "SUCCESS"
    assert response.data["created"] == 2
    animal = Animal.objects.get(tenant=tenant, code="XL-1")
    assert animal.birth_date == date(2021, 3, 10)
    assert str(animal.weight_kg) == "450.50"


def test_xlsx_row_errors_use_the_same_validation_response(tenant_admin):
    tenant, admin = tenant_admin
    upload = _xlsx(
        [
            [*ANIMAL_HEADER, "location", "purchase_price"],
            [*ANIMAL_ROW, "Establo", 1500000],
            [
                "XL-2",
                "Pepa",
                "perro",
                "Duroc",
                date(2022, 1, 5),
                120,
                "sano",
                "macho",
                "Corral",
                1000,
            ],
        ]
    )

    response = _post(admin, ANIMALS_URL, upload)

    assert response.status_code == 400
    assert response.data["status"] == "VALIDATION_FAILED"
    assert response.data["error_rows"] == [2]
    assert "type" in response.data["errors"][0]["fields"]
    assert Animal.objects.filter(tenant=tenant).count() == 0


def test_xlsx_flags_codes_repeated_in_the_file(tenant_admin):
    _, admin = tenant_admin
    row = [*ANIMAL_ROW, "Establo", 1000]
    upload = _xlsx([[*ANIMAL_HEADER, "location", "purchase_price"], row, row])

    response = _post(admin, ANIMALS_URL, upload)

    assert response.status_code == 400
    assert response.data["error_rows"] == [1, 2]


def test_xlsx_crops_and_empty_rows_and_numeric_cells(tenant_admin):
    tenant, admin = tenant_admin
    upload = _xlsx(
        [
            ["code", "type", "name", "variety", "location", "area_hectares", "planting_date"],
            [1001, "Frutales", "Banano", "Hartón", "Lote 1", 2.5, date(2025, 1, 15)],
            [None, None, None, None, None, None, None],
            # Old species label and no name: the alias sets both.
            ["CUL-2", "Plátano", None, "Criolla", "Lote 2", 3, date(2025, 2, 1)],
        ]
    )

    response = _post(admin, CROPS_URL, upload)

    assert response.status_code == 201, response.data
    assert response.data["created"] == 2
    rows = Crop.objects.filter(tenant=tenant).values_list("code", "type", "name", "location")
    assert set(rows) == {
        ("1001", "frutales", "Banano", "Lote 1"),
        ("CUL-2", "frutales", "Plátano", "Lote 2"),
    }


def test_xlsx_health_accepts_animal_code_column(tenant_admin):
    tenant, admin = tenant_admin
    Animal.objects.create(
        tenant=tenant,
        code="ANI-001",
        name="L",
        type="bovino",
        birth_date=date(2020, 1, 15),
        weight_kg=100,
        purchase_price=1000,
        location="x",
    )
    upload = _xlsx(
        [
            [
                "animal_code",
                "vaccine_name",
                "applied_at",
                "expires_at",
                "dose",
                "unit",
                "result",
                "event_type",
                "responsible",
                "hours_worked",
            ],
            [
                "ANI-001",
                "Aftosa",
                date(2025, 3, 14),
                date(2026, 3, 14),
                2,
                "ml",
                "exitoso",
                "vacunacion",
                str(admin.id),
                1,
            ],
        ]
    )

    response = _post(admin, VACCINES_URL, upload)

    assert response.status_code == 201, response.data
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 1


def test_xlsx_supplies_wiring(tenant_admin):
    tenant, admin = tenant_admin
    upload = _xlsx(
        [["name", "category", "quantity", "unit"], ["Sal", "alimento", 12, "kg"]],
    )

    response = _post(admin, SUPPLIES_URL, upload)

    assert response.status_code == 201, response.data
    assert Supply.objects.filter(tenant=tenant, name="Sal").exists()


def test_xlsx_import_is_admin_only(tenant_admin):
    tenant, _ = tenant_admin
    operator = User.objects.create_user(
        email="op@excel.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )

    response = _post(operator, ANIMALS_URL, _xlsx([ANIMAL_HEADER, ANIMAL_ROW]))

    assert response.status_code == 403


def test_json_records_still_work_and_empty_is_refused(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(ANIMALS_URL, {"records": []}, format="json")

    assert response.status_code == 400
    assert response.data["detail"] == "Se requiere una lista de registros."


# ── Seguridad del archivo ─────────────────────────────────────────────────────


def _upload(content, name="datos.xlsx"):
    return SimpleUploadedFile(name, content, content_type=XLSX_TYPE)


def _zip_with(names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, "x")
    return buf.getvalue()


def test_xls_is_refused_by_content_even_if_named_xlsx(tenant_admin):
    _, admin = tenant_admin
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600

    response = _post(admin, ANIMALS_URL, _upload(ole))

    assert response.status_code == 400
    assert ".xls" in response.data["detail"]


def test_csv_renamed_to_xlsx_is_refused(tenant_admin):
    _, admin = tenant_admin

    response = _post(admin, ANIMALS_URL, _upload(b"code,name\nA,B\n"))

    assert response.status_code == 400
    assert "no es un libro de Excel" in response.data["detail"]


def test_workbook_with_macros_is_refused(tenant_admin):
    _, admin = tenant_admin
    content = _zip_with(["[Content_Types].xml", "xl/workbook.xml", "xl/vbaProject.bin"])

    response = _post(admin, ANIMALS_URL, _upload(content, "macros.xlsx"))

    assert response.status_code == 400
    assert "macros" in response.data["detail"]


def test_zip_that_is_not_a_workbook_is_refused(tenant_admin):
    _, admin = tenant_admin

    response = _post(admin, ANIMALS_URL, _upload(_zip_with(["hola.txt"])))

    assert response.status_code == 400


def test_corrupt_zip_is_refused(tenant_admin):
    _, admin = tenant_admin

    response = _post(admin, ANIMALS_URL, _upload(b"PK\x03\x04garbage"))

    assert response.status_code == 400


def test_oversized_file_is_refused(tenant_admin, monkeypatch):
    _, admin = tenant_admin
    monkeypatch.setattr(spreadsheet, "MAX_XLSX_BYTES", 100)

    response = _post(admin, ANIMALS_URL, _xlsx([ANIMAL_HEADER, ANIMAL_ROW]))

    assert response.status_code == 400
    assert "supera" in response.data["detail"]


def test_unpacked_size_cap_stops_zip_bombs(tenant_admin, monkeypatch):
    _, admin = tenant_admin
    monkeypatch.setattr(spreadsheet, "MAX_XLSX_UNPACKED_BYTES", 10)

    response = _post(admin, ANIMALS_URL, _xlsx([ANIMAL_HEADER, ANIMAL_ROW]))

    assert response.status_code == 400
    assert "demasiado grande" in response.data["detail"]


def test_row_cap(tenant_admin, monkeypatch):
    _, admin = tenant_admin
    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_ROWS", 1)

    response = _post(admin, ANIMALS_URL, _xlsx([ANIMAL_HEADER, ANIMAL_ROW, ["XL-9", "x"]]))

    assert response.status_code == 400
    assert "más de 1 filas" in response.data["detail"]


def test_unknown_columns_are_refused(tenant_admin):
    _, admin = tenant_admin

    response = _post(admin, ANIMALS_URL, _xlsx([["code", "tenant"], ["A", "x"]]))

    assert response.status_code == 400
    assert "'tenant'" in response.data["detail"]


def test_read_only_columns_are_not_accepted(tenant_admin):
    _, admin = tenant_admin

    response = _post(admin, ANIMALS_URL, _xlsx([["code", "id"], ["A", "x"]]))

    assert response.status_code == 400


def test_formulas_are_not_evaluated():
    wb = Workbook()
    ws = wb.active
    ws.append(["code"])
    ws.append(["=1+1"])
    buf = io.BytesIO()
    wb.save(buf)

    records = spreadsheet.read_xlsx_records(_upload(buf.getvalue()), ["code"])

    # openpyxl in data_only mode returns the cached value; a file that was never
    # calculated has none, so the cell comes back empty and never as a result.
    assert records == []


def test_xlsx_accepts_spanish_template_headers_across_modules(tenant_admin):
    from facilities.models import Facility

    tenant, admin = tenant_admin
    sede = Facility.objects.create(tenant=tenant, name="Sede Norte", type="finca")
    # From Profesional the supply's Proveedor must be a supplier of Finanzas.
    from finance.models import Supplier

    Supplier.objects.create(tenant=tenant, name="AgroInsumos")

    animals_upload = _xlsx(
        [
            [
                "ID",
                "Nombre",
                "Tipo",
                "Raza",
                "Sexo",
                "Peso",
                "Ubicación",
                "Sede",
                "Salud",
                "Nacimiento",
                "Precio adq.",
                "Fecha adq.",
                "Finalidad",
                "Notas",
            ],
            [
                "BOV-010",
                "Canela",
                "Bovino",
                "Jersey",
                "Hembra",
                420,
                "Potrero 1",
                "Sede Norte",
                "Saludable",
                date(2022, 5, 10),
                1800000,
                date(2023, 6, 1),
                "Leche, Reproduccion",
                "Lote principal",
            ],
        ]
    )
    res_animals = _post(admin, ANIMALS_URL, animals_upload)
    assert res_animals.status_code == 201, res_animals.data
    animal = Animal.objects.get(tenant=tenant, code="BOV-010")
    # One "Finalidad" cell carries several purposes, split on the comma.
    assert animal.purposes == ["leche", "reproduccion"]
    assert animal.facility_id == sede.pk
    assert animal.health_status == "sano"
    assert animal.sex == "hembra"

    supplies_upload = _xlsx(
        [
            [
                "ID",
                "Nombre",
                "Tipo",
                "Proveedor",
                "Cantidad",
                "Unidad",
                "Mínimo",
                "Ubicación",
                "Sede",
                "Última compra",
                "Costo unit.",
                "Notas",
            ],
            [
                "ALI-010",
                "Sal Mineralizada",
                "Alimento",
                "AgroInsumos",
                25,
                "kg",
                5,
                "Bodega 1",
                "Sede Norte",
                date(2026, 2, 1),
                12000,
                "Sin humedad",
            ],
        ]
    )
    res_supplies = _post(admin, SUPPLIES_URL, supplies_upload)
    assert res_supplies.status_code == 201, res_supplies.data
    supply = Supply.objects.get(tenant=tenant, name="Sal Mineralizada")
    assert supply.facility_id == sede.pk
    assert supply.category == "alimento"
