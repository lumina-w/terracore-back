import base64
import json

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant


@pytest.fixture(autouse=True)
def _clear_cache():
    """El throttling de DRF vive en caché; sin esto el conteo de un test
    contamina al siguiente y los fallos dependen del orden de ejecución."""
    cache.clear()
    yield
    cache.clear()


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


@pytest.fixture(autouse=True)
def _default_facility_on_creates(request, monkeypatch):
    if request.node.get_closest_marker("no_default_facility"):
        return
    original = APIClient.post

    def post(self, path, data=None, *args, **kwargs):
        return original(self, path, _with_default_facility(self, path, data), *args, **kwargs)

    monkeypatch.setattr(APIClient, "post", post)
