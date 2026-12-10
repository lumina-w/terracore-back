import base64
import json
import uuid

import pytest
import requests
from django.core.cache import cache
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

# Signed Lúmina OS requests for the catalog tests.
pytest_plugins = ["tests.catalog_fixtures"]


@pytest.fixture(autouse=True)
def _clear_cache():
    """El throttling de DRF vive en caché; sin esto el conteo de un test
    contamina al siguiente y los fallos dependen del orden de ejecución."""
    cache.clear()
    yield
    cache.clear()


class _WompiNetworkClosed:
    """Reemplaza a `requests` dentro de `billing.wompi_service` en los tests.

    Toda petición falla como una red caída. Un test que prueba una llamada a
    Wompi mockea el método que le toca (`billing.wompi_service.requests.post`,
    `.get` o `.put`) y ese mock reemplaza al de aquí.
    """

    HTTPError = requests.HTTPError

    @staticmethod
    def _closed(*args, **kwargs):
        raise requests.ConnectionError("Los tests no hablan con Wompi: mockea la llamada.")

    get = post = put = _closed


@pytest.fixture(autouse=True)
def _no_real_wompi_calls(monkeypatch):
    """Ningún test sale a Wompi, ni por un camino que olvidó mockear (quitar o
    reemplazar una tarjeta anula su fuente de pago, por ejemplo)."""
    from billing import wompi_service

    monkeypatch.setattr(wompi_service, "requests", _WompiNetworkClosed())


@pytest.fixture
def two_tenants(db):
    tenant_a = Tenant.objects.create(name="Tenant A")
    tenant_b = Tenant.objects.create(name="Tenant B")
    return tenant_a, tenant_b


@pytest.fixture
def users(two_tenants):
    tenant_a, _ = two_tenants
    if tenant_a.plan != "profesional":
        tenant_a.plan = "profesional"
        tenant_a.save(update_fields=["plan"])
    admin = User.objects.create_user(
        email="admin@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="operator@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.OPERATOR,
    )
    readonly = User.objects.create_user(
        email="readonly@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.READONLY,
    )
    return admin, operator, readonly


@pytest.fixture
def auth_client():
    def _make(user):
        token = CustomTokenObtainPairSerializer.get_token(user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
        return client

    return _make


# ── Sede por defecto en las altas de los tests ──────────────────────────────────
#
# Una sede es obligatoria al crear (`PermittedFacilityField`, `docs/API.md § Sede
# obligatoria`). La mayoría de los tests no trata de la sede: crean un animal, un lote
# o un insumo para probar otra cosa. Igual que el cliente real, que manda la sede de
# la pantalla, el `APIClient.post` de los tests añade la sede del tenant del token
# (la crea si no hay) a las altas que no traen la clave `facility`, a los importes CSV
# (en la raíz del cuerpo) y a los registros nuevos del push de `/sync/`.
#
# Solo rellena lo que falta: un test que manda `facility` (incluso `None`) lo conserva.
# Los tests que prueban la propia regla lo desactivan con
# `pytestmark = pytest.mark.no_default_facility`.

_FACILITY_CREATE_PATHS = {
    "/api/v1/animals/",
    "/api/v1/crops/",
    "/api/v1/production/batches/",
    "/api/v1/inventory/supplies/",
    "/api/v1/inventory/tools/",
    "/api/v1/finance/purchases/",
    "/api/v1/finance/losses/",
}
_FACILITY_IMPORT_PATHS = {
    "/api/v1/animals/import/",
    "/api/v1/crops/import/",
    "/api/v1/production/batches/import/",
    "/api/v1/inventory/supplies/import/",
    "/api/v1/inventory/tools/import/",
}
_SYNC_PATH = "/api/v1/sync/"


def _tenant_id_of(client):
    header = getattr(client, "_credentials", {}).get("HTTP_AUTHORIZATION", "")
    if not header.startswith("Bearer "):
        return None
    try:
        payload = header.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("tenant_id")
    except IndexError, ValueError:
        return None


def _default_facility_id(tenant_id):
    from facilities.models import Facility

    facility = (
        Facility.objects.filter(tenant_id=tenant_id, deleted_at__isnull=True)
        .order_by("created_at")
        .first()
    )
    if facility is None:
        facility = Facility.objects.create(tenant_id=tenant_id, name="Sede de pruebas")
    return str(facility.pk)


def _is_new_sync_record(spec, record):
    if not isinstance(record, dict) or "facility" in record:
        return False
    try:
        return not spec.model.objects.filter(pk=record.get("id")).exists()
    except ValidationError, ValueError:
        return False  # id inválido: lo rechaza el push, no es un alta con sede


def _with_default_facility(client, path, data):
    if not isinstance(data, dict):
        return data
    base = path.split("?")[0]
    if base not in _FACILITY_CREATE_PATHS | _FACILITY_IMPORT_PATHS | {_SYNC_PATH}:
        return data
    tenant_id = _tenant_id_of(client)
    if tenant_id is None:
        return data

    if base in _FACILITY_CREATE_PATHS or base in _FACILITY_IMPORT_PATHS:
        if "facility" in data:
            return data
        return {**data, "facility": _default_facility_id(tenant_id)}

    from sync.services import SYNC_MODELS

    out = dict(data)
    for spec in SYNC_MODELS:
        if spec.facility_field != "facility" or not isinstance(out.get(spec.key), list):
            continue
        records = []
        for record in out[spec.key]:
            if _is_new_sync_record(spec, record):
                record = {**record, "facility": _default_facility_id(tenant_id)}
            records.append(record)
        out[spec.key] = records
    return out


# ── Costos por defecto en las altas de los tests ───────────────────────────────
#
# Cada módulo operativo exige su costo al crear (`RequiredOnCreateCostField`; el 0 es
# "sin costo"), y el animal su fecha de adquisición. Como con la sede, la mayoría de
# los tests no trata de eso: el `APIClient.post` añade `0` (o la fecha de hoy) a las
# altas, a las filas de un importe y a los registros nuevos del push de `/sync/` que no
# traen la clave. Solo rellena lo que falta. Los tests de la propia regla lo
# desactivan con `pytestmark = pytest.mark.no_default_costs`.


def _cost_defaults():
    from django.utils import timezone

    today = timezone.localdate().isoformat()
    return {
        "animals": {"acquired_at": today, "sex": "hembra", "purposes": ["reproduccion"]},
        "crops": {
            "planting_cost": "0",
            "maintenance_cost": "0",
            "name": "Cultivo de pruebas",
            "variety": "Criolla",
            "location": "Lote de pruebas",
        },
        "supplies": {
            "unit_cost": "0",
            "quantity": "0",
            "min_quantity": "0",
            # Empty: from Profesional a supplier must exist in Finanzas
            # (`SupplySerializer.validate_supplier`), and most tests are not about that.
            "supplier": "",
            "location": "Bodega de pruebas",
            "last_purchase": today,
        },
        "tools": {"purchase_cost": "0", "maintenance_cost": "0", "last_maintenance": today},
        "production_batches": {"cost": "0", "sale_price": "0", "hours_worked": "0"},
        "vaccine_records": {
            "treatment_cost": "0",
            "dose": "1",
            "unit": "ml",
            "result": "exitoso",
            "event_type": "vacunacion",
            "hours_worked": "0",
        },
        "suppliers": {
            "nit": "900000000-5",
            "contact_name": "Contacto",
            "phone": "3000000000",
            "email": "proveedor@example.com",
            "address": "Calle 1",
        },
        "purchases": {"invoice_number": "F-0001"},
        "losses": {"quantity": "1"},
        "facilities": {"type": "farm", "address": "Vereda de pruebas", "is_active": True},
        "users": {
            "full_name": "Usuario de pruebas",
            "role": "operator",
            "phone": "+57 3000000000",
            "position": "Operario",
            "documento_tipo": "CC",
            "documento": "1000000000",
        },
    }


_COST_CREATE_PATHS = {
    "/api/v1/animals/": "animals",
    "/api/v1/crops/": "crops",
    "/api/v1/inventory/supplies/": "supplies",
    "/api/v1/inventory/tools/": "tools",
    "/api/v1/production/batches/": "production_batches",
    "/api/v1/health/vaccines/": "vaccine_records",
    "/api/v1/finance/suppliers/": "suppliers",
    "/api/v1/finance/purchases/": "purchases",
    "/api/v1/finance/losses/": "losses",
    "/api/v1/facilities/": "facilities",
    "/api/v1/auth/users/": "users",
}
_COST_IMPORT_PATHS = {path + "import/": key for path, key in _COST_CREATE_PATHS.items()}


def _fill(record, defaults):
    if not isinstance(record, dict):
        return record
    filled = {**{k: v for k, v in defaults.items() if k not in record}, **record}
    # Una línea de compra sin insumo ni descripción: se le pone una descripción.
    if isinstance(filled.get("items"), list):
        filled["items"] = [
            (
                {"description": "Línea de pruebas", **item}
                if isinstance(item, dict) and not item.get("supply")
                else item
            )
            for item in filled["items"]
        ]
    return filled


def _actor_id_of(client):
    forced = getattr(getattr(client, "handler", None), "_force_user", None)
    if forced is not None:
        return getattr(forced, "pk", None)
    header = getattr(client, "_credentials", {}).get("HTTP_AUTHORIZATION", "")
    if not header.startswith("Bearer "):
        return None
    try:
        payload = header.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("user_id")
    except IndexError, ValueError:
        return None


def _cost_defaults_for(client, wants_health):
    # The responsible of a health event must have the job title Veterinario. A
    # test that does not care about it posts as a user with no job title: that
    # user becomes the vet and the default responsible, so no extra user shows up
    # in counts or notifications. A user with another job title is left alone.
    defaults = _cost_defaults()
    actor_id = _actor_id_of(client) if wants_health else None
    if actor_id:
        User.objects.filter(pk=actor_id, position="").update(position="Veterinario")
        defaults["vaccine_records"] = {
            **defaults["vaccine_records"],
            "responsible": str(actor_id),
        }
    return defaults


def _with_default_costs(client, path, data):
    if not isinstance(data, dict):
        return data
    base = path.split("?")[0]
    if base in _COST_CREATE_PATHS:
        return _fill(
            data,
            _cost_defaults_for(client, _COST_CREATE_PATHS[base] == "vaccine_records")[
                _COST_CREATE_PATHS[base]
            ],
        )
    if base in _COST_IMPORT_PATHS and isinstance(data.get("records"), list):
        key = _COST_IMPORT_PATHS[base]
        defaults = _cost_defaults_for(client, key == "vaccine_records")[key]
        return {**data, "records": [_fill(r, defaults) for r in data["records"]]}
    if base == _SYNC_PATH:
        from sync.services import SYNC_MODELS

        defaults_by_key = _cost_defaults_for(client, bool(data.get("vaccine_records")))
        out = dict(data)
        for spec in SYNC_MODELS:
            if spec.key not in defaults_by_key or not isinstance(out.get(spec.key), list):
                continue
            out[spec.key] = [
                (
                    _fill(r, defaults_by_key[spec.key])
                    if isinstance(r, dict) and not r.get("deleted_at") and _is_new_sync_id(spec, r)
                    else r
                )
                for r in out[spec.key]
            ]
        return out
    return data


def _is_new_sync_id(spec, record):
    try:
        return not spec.model.objects.filter(pk=record.get("id")).exists()
    except ValidationError, ValueError:
        return False


# ── Aceptación de los Términos en las altas de los tests ────────────────────────
#
# Crear una cuenta exige `accept_terms: true` (`register/`, y `google/` cuando el
# correo no tiene cuenta). Como con la sede y los costos, la mayoría de los tests
# registra a alguien para probar otra cosa: igual que el cliente real, que manda la
# casilla marcada, el `APIClient.post` añade `accept_terms` a esas dos rutas cuando
# no viene. Solo rellena lo que falta. Los tests de la propia regla lo desactivan
# con `pytestmark = pytest.mark.no_default_terms`.

_TERMS_PATHS = {"/api/v1/auth/register/", "/api/v1/auth/google/"}


def _with_default_terms(path, data):
    if not isinstance(data, dict) or path.split("?")[0] not in _TERMS_PATHS:
        return data
    return data if "accept_terms" in data else {**data, "accept_terms": True}


@pytest.fixture(autouse=True)
def _default_terms_on_signups(request, monkeypatch):
    if request.node.get_closest_marker("no_default_terms"):
        return
    original = APIClient.post

    def post(self, path, data=None, *args, **kwargs):
        return original(self, path, _with_default_terms(path, data), *args, **kwargs)

    monkeypatch.setattr(APIClient, "post", post)


@pytest.fixture(autouse=True)
def _default_costs_on_creates(request, monkeypatch):
    if request.node.get_closest_marker("no_default_costs"):
        return
    original = APIClient.post

    def post(self, path, data=None, *args, **kwargs):
        return original(self, path, _with_default_costs(self, path, data), *args, **kwargs)

    monkeypatch.setattr(APIClient, "post", post)


@pytest.fixture(autouse=True)
def _default_facility_on_creates(request, monkeypatch):
    if request.node.get_closest_marker("no_default_facility"):
        return
    original = APIClient.post

    def post(self, path, data=None, *args, **kwargs):
        return original(self, path, _with_default_facility(self, path, data), *args, **kwargs)

    monkeypatch.setattr(APIClient, "post", post)


# ── Origen por defecto de los lotes de producción ──────────────────────────────
#
# Un lote pecuario exige al menos un animal compatible en su sede y ubicación, y uno
# agrícola su ciclo de cultivo (`production.services.validate_batch_origin`). Como
# con la sede y los costos, la mayoría de los tests de lotes no trata de eso: el
# `APIClient.post` crea un animal (o un cultivo) compatible y lo vincula a las altas,
# filas de importe y registros nuevos de `/sync/` que no traen `animals` ni `crop`.
# Los tests de la propia regla lo apagan con `pytestmark = pytest.mark.no_default_origin`.

_TEST_PLACE = "Lote de pruebas"
_BATCH_CREATE_PATH = "/api/v1/production/batches/"


def _default_origin(tenant_id, record):
    from animals.models import Animal
    from crops.models import Crop
    from production.catalog import AGRICOLA, type_branch
    from production.models import LEGACY_TYPES

    if not isinstance(record, dict) or record.get("deleted_at"):
        return record
    if "animals" in record or record.get("crop"):
        return record
    product_type = record.get("product_type")
    product_type = LEGACY_TYPES.get(product_type, (product_type, ""))[0]
    branch = record.get("branch") or type_branch(product_type)
    if record.get("product_type") == "cultivo":
        branch = AGRICOLA
    facility_id = record.get("facility") or _default_facility_id(tenant_id)
    if branch == AGRICOLA:
        crop_types = {
            "frutas": "frutales",
            "cafe_cacao": "bebidas",
            "forrajes": "forrajeros",
        }
        crop = Crop.objects.create(
            tenant_id=tenant_id,
            facility_id=facility_id,
            code=f"TST-{uuid.uuid4().hex[:8]}",
            type=crop_types.get(product_type, product_type if product_type != "otro" else "otro"),
            name="Cultivo de pruebas",
            variety="Criolla",
            location=_TEST_PLACE,
            area_hectares="100",
            planting_date="2000-01-01",
            planting_cost="0",
            maintenance_cost="0",
        )
        return {**record, "crop": str(crop.pk)}
    if product_type == "apicolas":
        return {"location": _TEST_PLACE, **record}
    kinds = {
        "huevos": ("avicola", "gallina"),
        "fibras": ("ovino", ""),
    }
    animal_type, species = kinds.get(product_type, ("bovino", ""))
    animal = Animal.objects.create(
        tenant_id=tenant_id,
        facility_id=facility_id,
        code=f"TST-{uuid.uuid4().hex[:8]}",
        name="Animal de pruebas",
        type=animal_type,
        species=species,
        breed="Criolla",
        sex="hembra",
        birth_date="2000-01-01",
        acquired_at="2000-01-01",
        weight_kg="100",
        location=record.get("location") or _TEST_PLACE,
        purchase_price="0",
    )
    return {"location": _TEST_PLACE, **record, "animals": [str(animal.pk)]}


def _with_default_origin(client, path, data):
    if not isinstance(data, dict):
        return data
    base = path.split("?")[0]
    tenant_id = _tenant_id_of(client)
    if tenant_id is None:
        return data
    if base == _BATCH_CREATE_PATH:
        return _default_origin(tenant_id, data)
    if base == _BATCH_CREATE_PATH + "import/" and isinstance(data.get("records"), list):
        return {**data, "records": [_default_origin(tenant_id, r) for r in data["records"]]}
    if base == _SYNC_PATH and isinstance(data.get("production_batches"), list):
        from production.models import ProductionBatch

        records = []
        for r in data["production_batches"]:
            try:
                new = (
                    isinstance(r, dict)
                    and not ProductionBatch.objects.filter(pk=r.get("id")).exists()
                )
            except ValidationError, ValueError:
                new = False
            records.append(_default_origin(tenant_id, r) if new else r)
        return {**data, "production_batches": records}
    return data


@pytest.fixture(autouse=True)
def _default_origin_on_creates(request, monkeypatch):
    if request.node.get_closest_marker("no_default_origin"):
        return
    original = APIClient.post

    def post(self, path, data=None, *args, **kwargs):
        return original(self, path, _with_default_origin(self, path, data), *args, **kwargs)

    monkeypatch.setattr(APIClient, "post", post)
