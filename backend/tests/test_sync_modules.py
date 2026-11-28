"""`/sync/` para los cinco módulos que faltaban: `facilities`, `crops`, `suppliers`,
`purchases` (con sus líneas anidadas) y `losses`.

Mismo contrato que los cinco primeros: pull acotado por tenant y sede, push con
ids del cliente, `version` y conflictos, borrado suave, `rejected` con `errors`,
rol y plan como en REST, e idempotencia al reenviar.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from finance.models import LossRecord, Purchase, PurchaseItem, Supplier
from inventory.models import StockMovement, Supply

SYNC_URL = "/api/v1/sync/"
TODAY = date.today()


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


def _user(tenant, role=User.Role.ADMIN):
    return User.objects.create_user(
        email=f"{role}-{uuid.uuid4().hex[:8]}@sync.test",
        password="pass1234",
        tenant=tenant,
        role=role,
    )


def _world(plan=Tenant.Plan.ENTERPRISE, role=User.Role.ADMIN):
    tenant = Tenant.objects.create(name=f"Finca {uuid.uuid4().hex[:6]}", plan=plan)
    return tenant, _user(tenant, role)


def _push(user, payload):
    resp = _client(user).post(SYNC_URL, payload, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _pull(user, **params):
    resp = _client(user).get(SYNC_URL, params)
    assert resp.status_code == 200, resp.content
    return resp.json()


def _rejected(data, key=None):
    rows = [r for r in data["rejected"] if key is None or r["model"] == key]
    assert len(rows) == 1, data
    return rows[0]


def _facility(tenant, name="Sede A", **kw):
    return Facility.objects.create(tenant=tenant, name=name, **kw)


def _scoped(tenant, facility, role=User.Role.OPERATOR):
    user = _user(tenant, role)
    UserFacilityPermission.objects.create(tenant=tenant, user=user, facility=facility)
    return user


def _crop_record(**kw):
    rec = {
        "id": str(uuid.uuid4()),
        "code": "CUL-001",
        "type": "bebidas",
        "variety": "CCN-51",
        "area_hectares": "2.50",
        "planting_date": "2025-03-01",
        "status": "activo",
        "version": 1,
    }
    rec.update(kw)
    return rec


def _crop(tenant, code="CUL-001", **kw):
    defaults = dict(type="bebidas", area_hectares=Decimal("1.00"), planting_date=date(2025, 1, 1))
    defaults.update(kw)
    return Crop.objects.create(tenant=tenant, code=code, **defaults)


def _supplier(tenant, name="Agro S.A.", **kw):
    return Supplier.objects.create(tenant=tenant, name=name, **kw)


def _supply(tenant, code="INS-1", quantity="10.00"):
    return Supply.objects.create(
        tenant=tenant,
        code=code,
        name="Concentrado",
        category="alimento",
        quantity=Decimal(quantity),
        min_quantity=Decimal("1.00"),
        unit="kg",
        unit_cost=Decimal("2.00"),
    )


def _animal(tenant, code="AN-1", **kw):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name="Vaca",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero",
        purchase_price=Decimal("1000.00"),
        **kw,
    )


def _purchase_record(supplier, items=None, **kw):
    rec = {
        "id": str(uuid.uuid4()),
        "supplier": str(supplier.pk),
        "date": TODAY.isoformat(),
        "invoice_number": "F-1",
        "status": "pendiente",
        "version": 1,
        "items": (
            items
            if items is not None
            else [
                {
                    "id": str(uuid.uuid4()),
                    "description": "Sal",
                    "quantity": "2",
                    "unit_cost": "10.00",
                },
                {
                    "id": str(uuid.uuid4()),
                    "description": "Maíz",
                    "quantity": "3",
                    "unit_cost": "5.50",
                },
            ]
        ),
    }
    rec.update(kw)
    return rec


def _loss_record(**kw):
    rec = {
        "id": str(uuid.uuid4()),
        "cause": "clima",
        "description": "Granizada",
        "estimated_value": "150000.00",
        "occurred_at": TODAY.isoformat(),
        "version": 1,
    }
    rec.update(kw)
    return rec


# ── Pull común ───────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_pull_trae_las_claves_nuevas_y_models_las_filtra():
    tenant, admin = _world()
    _facility(tenant)
    _crop(tenant)
    _supplier(tenant)

    data = _pull(admin)
    for key in ("facilities", "crops", "suppliers", "purchases", "losses"):
        assert key in data
    assert len(data["facilities"]) == len(data["crops"]) == len(data["suppliers"]) == 1

    only = _pull(admin, models="crops,losses")
    assert set(only) == {"server_timestamp", "facility_scope", "crops", "losses"}


@pytest.mark.django_db
def test_pull_last_sync_solo_filas_cambiadas():
    tenant, admin = _world()
    old = _supplier(tenant, "Viejo")
    Supplier.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(hours=2))
    _supplier(tenant, "Nuevo")

    since = (timezone.now() - timedelta(hours=1)).isoformat()
    data = _pull(admin, last_sync=since, models="suppliers")
    assert [r["name"] for r in data["suppliers"]] == ["Nuevo"]


@pytest.mark.django_db
def test_pull_pagina_con_cursor_en_un_modelo_nuevo(monkeypatch):
    import sync.services as services

    monkeypatch.setattr(services, "PAGE_SIZE", 2)
    tenant, admin = _world()
    for i in range(5):
        _supplier(tenant, f"Prov {i}")

    seen = []
    params = {"models": "suppliers"}
    for _ in range(5):
        data = _pull(admin, **params)
        seen += [r["id"] for r in data["suppliers"]]
        if not data.get("suppliers_has_more"):
            break
        params["suppliers_cursor"] = data["suppliers_cursor"]
    assert len(seen) == len(set(seen)) == 5


@pytest.mark.django_db
def test_pull_no_mezcla_tenants():
    tenant, admin = _world()
    other, _ = _world()
    _facility(other, "Ajena")
    _crop(other, "AJ-1")
    _supplier(other, "Ajeno")

    data = _pull(admin)
    assert data["facilities"] == [] and data["crops"] == [] and data["suppliers"] == []


# ── facilities ───────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_facility_crear_editar_borrar_offline():
    tenant, admin = _world()
    fid = str(uuid.uuid4())

    data = _push(admin, {"facilities": [{"id": fid, "name": "Finca Norte", "type": "farm"}]})
    assert data["accepted"] == [fid] and data["rejected"] == []
    fac = Facility.objects.get(pk=fid)
    assert fac.tenant == tenant and fac.version == 1

    data = _push(admin, {"facilities": [{"id": fid, "name": "Finca Norte 2", "version": 1}]})
    assert data["accepted"] == [fid]
    fac.refresh_from_db()
    assert fac.name == "Finca Norte 2" and fac.version == 2

    data = _push(admin, {"facilities": [{"id": fid, "version": 2, "deleted_at": "2026-01-01"}]})
    assert data["accepted"] == [fid]
    fac.refresh_from_db()
    assert fac.deleted_at is not None and fac.version == 3
    pulled = _pull(admin, models="facilities")["facilities"]
    assert pulled[0]["deleted_at"] is not None


@pytest.mark.django_db
def test_facility_conflicto_de_version():
    tenant, admin = _world()
    fac = _facility(tenant)
    Facility.objects.filter(pk=fac.pk).update(version=3, name="Servidor")

    data = _push(admin, {"facilities": [{"id": str(fac.pk), "name": "Cliente", "version": 1}]})
    assert data["accepted"] == []
    assert data["conflicts"][0]["name"] == "Servidor"
    fac.refresh_from_db()
    assert fac.name == "Servidor"


@pytest.mark.django_db
def test_facility_reenviar_el_alta_no_duplica():
    tenant, admin = _world()
    rec = {"id": str(uuid.uuid4()), "name": "Única"}
    _push(admin, {"facilities": [rec]})
    data = _push(admin, {"facilities": [rec]})
    assert data["rejected"] == []
    assert Facility.objects.filter(tenant=tenant, name="Única").count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("role", [User.Role.OPERATOR, User.Role.READONLY])
def test_facility_solo_admin_escribe(role):
    tenant, user = _world(role=role)
    data = _push(user, {"facilities": [{"id": str(uuid.uuid4()), "name": "X"}]})
    assert data["accepted"] == []
    assert "administrador" in _rejected(data)["detail"]
    assert not Facility.objects.filter(tenant=tenant).exists()


@pytest.mark.django_db
def test_facility_operario_no_edita_ni_borra():
    tenant, _ = _world()
    op = _user(tenant, User.Role.OPERATOR)
    fac = _facility(tenant)

    data = _push(op, {"facilities": [{"id": str(fac.pk), "name": "Otro", "version": 1}]})
    assert _rejected(data)["record"]["name"] == "Sede A"
    data = _push(op, {"facilities": [{"id": str(fac.pk), "version": 1, "deleted_at": "x"}]})
    assert _rejected(data)["detail"] == "Solo un administrador puede eliminar registros."
    fac.refresh_from_db()
    assert fac.deleted_at is None and fac.name == "Sede A"


@pytest.mark.django_db
def test_facility_tope_de_plan_igual_que_rest():
    tenant, admin = _world(plan=Tenant.Plan.SEMILLA)
    _facility(tenant)  # Semilla: tope 1

    rest = _client(admin).post("/api/v1/facilities/", {"name": "Segunda"}, format="json")
    assert rest.status_code == 400

    fid = str(uuid.uuid4())
    data = _push(admin, {"facilities": [{"id": fid, "name": "Segunda"}]})
    rej = _rejected(data, "facilities")
    assert rej["detail"] == rest.json()["detail"]
    assert rej["code"] == "plan_limit_reached"
    for key in ("code", "resource", "limit", "plan", "next_plan", "current_count"):
        assert rej["errors"][key] == rest.json()[key]
    assert not Facility.objects.filter(pk=fid).exists()


@pytest.mark.django_db
def test_facility_tope_cuenta_las_del_mismo_push_y_enterprise_no_tiene():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)  # tope 5
    payload = {"facilities": [{"id": str(uuid.uuid4()), "name": f"S{i}"} for i in range(6)]}
    data = _push(admin, payload)
    assert len(data["accepted"]) == 5
    assert _rejected(data)["code"] == "plan_limit_reached"

    ent, ent_admin = _world(plan=Tenant.Plan.ENTERPRISE)
    data = _push(
        ent_admin, {"facilities": [{"id": str(uuid.uuid4()), "name": f"E{i}"} for i in range(7)]}
    )
    assert len(data["accepted"]) == 7


@pytest.mark.django_db
def test_facility_una_borrada_libera_cupo():
    tenant, admin = _world(plan=Tenant.Plan.SEMILLA)
    fac = _facility(tenant)
    new_id = str(uuid.uuid4())
    data = _push(
        admin,
        {
            "facilities": [
                {"id": str(fac.pk), "version": 1, "deleted_at": "x"},
                {"id": new_id, "name": "Reemplazo"},
            ]
        },
    )
    assert set(data["accepted"]) == {str(fac.pk), new_id}


@pytest.mark.django_db
def test_facility_nombre_duplicado_rechazado():
    tenant, admin = _world()
    _facility(tenant, "Repetida")
    data = _push(admin, {"facilities": [{"id": str(uuid.uuid4()), "name": "Repetida"}]})
    assert "name" in _rejected(data)["errors"]


@pytest.mark.django_db
def test_facility_validadores_de_campo_rest():
    tenant, admin = _world()
    data = _push(admin, {"facilities": [{"id": str(uuid.uuid4()), "name": "A", "type": "nave"}]})
    assert "type" in _rejected(data)["errors"]


@pytest.mark.django_db
def test_facility_id_de_otro_tenant_no_se_toca_ni_se_revela():
    tenant, admin = _world()
    other, _ = _world()
    foreign = _facility(other, "Ajena")
    data = _push(admin, {"facilities": [{"id": str(foreign.pk), "name": "Robada", "version": 1}]})
    rej = _rejected(data)
    assert rej["detail"] == "No se pudo guardar este registro." and rej["record"] is None
    foreign.refresh_from_db()
    assert foreign.name == "Ajena"


@pytest.mark.django_db
def test_facility_nueva_y_animal_que_la_usa_en_el_mismo_push():
    tenant, admin = _world()
    fid = str(uuid.uuid4())
    aid = str(uuid.uuid4())
    data = _push(
        admin,
        {
            "facilities": [{"id": fid, "name": "Nueva"}],
            "animals": [
                {
                    "id": aid,
                    "code": "A-9",
                    "name": "Toro",
                    "type": "bovino",
                    "breed": "Brahman",
                    "birth_date": "2020-01-01",
                    "weight_kg": "400",
                    "location": "x",
                    "purchase_price": "1",
                    "facility": fid,
                }
            ],
        },
    )
    assert data["rejected"] == [], data
    assert Animal.objects.get(pk=aid).facility_id == uuid.UUID(fid)


@pytest.mark.django_db
def test_facility_pull_igual_que_rest_lista_todas_a_un_usuario_acotado():
    tenant, _ = _world()
    a, b = _facility(tenant, "A"), _facility(tenant, "B")
    scoped = _scoped(tenant, a)
    rest = _client(scoped).get("/api/v1/facilities/").json()
    rest_ids = {r["id"] for r in (rest["results"] if isinstance(rest, dict) else rest)}
    sync_ids = {r["id"] for r in _pull(scoped, models="facilities")["facilities"]}
    assert sync_ids == rest_ids == {str(a.pk), str(b.pk)}


# ── crops ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
@pytest.mark.parametrize("plan", [Tenant.Plan.SEMILLA, Tenant.Plan.ENTERPRISE])
def test_crop_crear_editar_borrar_offline_en_cualquier_plan(plan):
    tenant, admin = _world(plan=plan)
    fac = _facility(tenant)
    rec = _crop_record(facility=str(fac.pk))

    data = _push(admin, {"crops": [rec]})
    assert data["accepted"] == [rec["id"]] and data["reconciled"] == []
    crop = Crop.objects.get(pk=rec["id"])
    assert crop.facility == fac and crop.version == 1 and crop.code == "CUL-001"

    data = _push(
        admin,
        {
            "crops": [
                {
                    "id": rec["id"],
                    "close_reason": "cosecha_final",
                    "closed_at": TODAY.isoformat(),
                    "version": 1,
                }
            ]
        },
    )
    assert data["accepted"] == [rec["id"]]
    crop.refresh_from_db()
    assert crop.status == "cosechado" and crop.version == 2

    data = _push(admin, {"crops": [{"id": rec["id"], "version": 2, "deleted_at": "x"}]})
    assert data["accepted"] == [rec["id"]]
    crop.refresh_from_db()
    assert crop.deleted_at is not None
    row = _pull(admin, models="crops")["crops"][0]
    assert row["deleted_at"] is not None and row["version"] == 3


@pytest.mark.django_db
def test_crop_nombre_y_ubicacion_ida_y_vuelta():
    tenant, admin = _world()
    fac = _facility(tenant)
    rec = _crop_record(facility=str(fac.pk), name="Cacao fino", location="Lote 3")

    data = _push(admin, {"crops": [rec]})
    assert data["accepted"] == [rec["id"]]
    row = _pull(admin, models="crops")["crops"][0]
    assert (row["type"], row["name"], row["location"]) == ("bebidas", "Cacao fino", "Lote 3")

    edit = {"id": rec["id"], "name": "Cacao CCN-51", "location": "Lote 4", "version": 1}
    data = _push(admin, {"crops": [edit]})
    assert data["accepted"] == [rec["id"]]
    row = _pull(admin, models="crops")["crops"][0]
    assert (row["name"], row["location"], row["version"]) == ("Cacao CCN-51", "Lote 4", 2)


@pytest.mark.django_db
@pytest.mark.no_default_costs
def test_crop_alta_offline_sin_nombre_ni_ubicacion_se_rechaza():
    tenant, admin = _world()
    rec = _crop_record(facility=str(_facility(tenant).pk), planting_cost="0", maintenance_cost="0")

    data = _push(admin, {"crops": [rec]})

    rejected = _rejected(data, "crops")
    assert {"name", "location"} <= set(rejected["errors"])
    assert not Crop.objects.filter(pk=rec["id"]).exists()


@pytest.mark.django_db
def test_crop_validadores_de_campo_rest():
    tenant, admin = _world()
    future = (TODAY + timedelta(days=5)).isoformat()
    data = _push(
        admin,
        {
            "crops": [
                _crop_record(planting_date=future),
                _crop_record(code="B", area_hectares="0"),
                _crop_record(code="C", type="uva"),
            ]
        },
    )
    assert data["accepted"] == []
    errors = [r["errors"] for r in data["rejected"]]
    assert "planting_date" in errors[0] and "area_hectares" in errors[1] and "type" in errors[2]


@pytest.mark.django_db
def test_crop_codigo_repetido_se_reasigna_y_se_informa():
    tenant, admin = _world()
    _crop(tenant, "CUL-001")
    rec = _crop_record(code="CUL-001")

    data = _push(admin, {"crops": [rec]})
    assert data["accepted"] == [rec["id"]] and data["rejected"] == []
    assert data["reconciled"][0]["model"] == "crops"
    assert data["reconciled"][0]["changes"] == {"code": {"sent": "CUL-001", "final": "CUL-002"}}
    assert data["reconciled"][0]["record"]["code"] == "CUL-002"
    assert Crop.objects.get(pk=rec["id"]).code == "CUL-002"


@pytest.mark.django_db
def test_crop_codigo_toma_el_siguiente_al_mas_alto_vigente():
    tenant, admin = _world()
    _crop(tenant, "CUL-001")
    _crop(tenant, "CUL-007")
    gone = _crop(tenant, "CUL-008")
    gone.soft_delete()
    data = _push(admin, {"crops": [_crop_record(code="CUL-001")]})
    # El borrado libera CUL-008: el siguiente al más alto vigente (CUL-007).
    assert data["reconciled"][0]["changes"]["code"]["final"] == "CUL-008"


@pytest.mark.django_db
def test_crop_con_el_codigo_de_uno_borrado_entra_sin_reconciliar():
    tenant, admin = _world()
    _crop(tenant, "CUL-001").soft_delete()
    rec = _crop_record(code="CUL-001")
    data = _push(admin, {"crops": [rec]})
    assert data["accepted"] == [rec["id"]] and data["reconciled"] == []
    assert Crop.objects.get(pk=rec["id"]).code == "CUL-001"


@pytest.mark.django_db
def test_crop_dos_dispositivos_con_el_mismo_codigo_en_un_push():
    tenant, admin = _world()
    a, b = _crop_record(code="CUL-001"), _crop_record(code="CUL-001")
    data = _push(admin, {"crops": [a, b]})
    assert set(data["accepted"]) == {a["id"], b["id"]}
    assert Crop.objects.get(pk=a["id"]).code == "CUL-001"
    assert Crop.objects.get(pk=b["id"]).code == "CUL-002"
    assert len(data["reconciled"]) == 1


@pytest.mark.django_db
def test_crop_codigo_sin_numero_recibe_sufijo():
    tenant, admin = _world()
    _crop(tenant, "LOTE")
    data = _push(admin, {"crops": [_crop_record(code="LOTE")]})
    assert data["reconciled"][0]["changes"]["code"]["final"] == "LOTE-2"


@pytest.mark.django_db
def test_crop_codigo_repetido_en_edicion_se_rechaza():
    tenant, admin = _world()
    _crop(tenant, "CUL-001")
    other = _crop(tenant, "CUL-002")
    data = _push(admin, {"crops": [{"id": str(other.pk), "code": "CUL-001", "version": 1}]})
    rej = _rejected(data)
    assert "code" in rej["errors"] and rej["record"]["code"] == "CUL-002"


@pytest.mark.django_db
def test_crop_reenviar_el_alta_no_duplica():
    tenant, admin = _world()
    rec = _crop_record()
    _push(admin, {"crops": [rec]})
    data = _push(admin, {"crops": [rec]})
    assert data["rejected"] == [] and data["reconciled"] == []
    assert Crop.objects.filter(tenant=tenant).count() == 1


@pytest.mark.django_db
def test_crop_reenviar_un_alta_reasignada_converge_con_la_copia_del_servidor():
    tenant, admin = _world()
    _crop(tenant, "CUL-001")
    rec = _crop_record(code="CUL-001")
    _push(admin, {"crops": [rec]})
    data = _push(admin, {"crops": [rec]})  # el cliente nunca recibió la primera respuesta
    assert Crop.objects.filter(tenant=tenant).count() == 2
    assert _rejected(data)["record"]["code"] == "CUL-002"


@pytest.mark.django_db
def test_crop_conflicto_de_version():
    tenant, admin = _world()
    crop = _crop(tenant)
    Crop.objects.filter(pk=crop.pk).update(version=4, variety="Servidor")
    data = _push(admin, {"crops": [{"id": str(crop.pk), "variety": "Cliente", "version": 2}]})
    assert data["conflicts"][0]["variety"] == "Servidor"
    crop.refresh_from_db()
    assert crop.variety == "Servidor"


@pytest.mark.django_db
def test_crop_roles():
    tenant, _ = _world()
    op = _user(tenant, User.Role.OPERATOR)
    ro = _user(tenant, User.Role.READONLY)
    crop = _crop(tenant)

    rec = _crop_record(code="OP-1")
    assert _push(op, {"crops": [rec]})["accepted"] == [rec["id"]]
    data = _push(op, {"crops": [{"id": str(crop.pk), "version": 1, "deleted_at": "x"}]})
    assert "administrador" in _rejected(data)["detail"]
    data = _push(ro, {"crops": [_crop_record(code="RO-1")]})
    assert "rol" in _rejected(data)["detail"]
    crop.refresh_from_db()
    assert crop.deleted_at is None


@pytest.mark.django_db
def test_crop_sede_de_otro_tenant_o_fuera_de_las_permitidas():
    tenant, _ = _world()
    a, b = _facility(tenant, "A"), _facility(tenant, "B")
    other, _ = _world()
    foreign = _facility(other, "Ajena")
    scoped = _scoped(tenant, a)

    data = _push(scoped, {"crops": [_crop_record(code="X1", facility=str(b.pk))]})
    assert "facility" in _rejected(data)["errors"]
    data = _push(scoped, {"crops": [_crop_record(code="X2", facility=str(foreign.pk))]})
    assert "facility" in _rejected(data)["errors"]
    ok = _crop_record(code="X3", facility=str(a.pk))
    assert _push(scoped, {"crops": [ok]})["accepted"] == [ok["id"]]


@pytest.mark.django_db
def test_crop_pull_y_edicion_recortados_por_sede():
    tenant, admin = _world()
    a, b = _facility(tenant, "A"), _facility(tenant, "B")
    ca, cb = _crop(tenant, "CA", facility=a), _crop(tenant, "CB", facility=b)
    _crop(tenant, "CN")  # sin sede: solo consolidado
    scoped = _scoped(tenant, a)

    ids = {r["id"] for r in _pull(scoped, models="crops")["crops"]}
    assert ids == {str(ca.pk)}
    assert len(_pull(admin, models="crops")["crops"]) == 3

    data = _push(scoped, {"crops": [{"id": str(cb.pk), "variety": "x", "version": 1}]})
    assert "sede" in _rejected(data)["detail"]
    cb.refresh_from_db()
    assert cb.variety == ""


@pytest.mark.django_db
def test_crop_id_de_otro_tenant():
    tenant, admin = _world()
    other, _ = _world()
    foreign = _crop(other, "AJ")
    data = _push(admin, {"crops": [{"id": str(foreign.pk), "variety": "x", "version": 1}]})
    assert _rejected(data)["record"] is None
    foreign.refresh_from_db()
    assert foreign.variety == ""


@pytest.mark.django_db
def test_crop_creado_y_borrado_offline_no_crea_nada():
    tenant, admin = _world()
    rec = _crop_record(deleted_at="2026-01-01T00:00:00Z")
    data = _push(admin, {"crops": [rec]})
    assert data["accepted"] == [rec["id"]]
    assert not Crop.objects.filter(pk=rec["id"]).exists()


@pytest.mark.django_db
def test_crop_lote_de_produccion_creado_offline_referencia_el_cultivo_del_mismo_push():
    tenant, admin = _world()
    rec = _crop_record()
    batch = {
        "id": str(uuid.uuid4()),
        "product_type": "cultivo",
        "quantity": "10",
        "unit": "kg",
        "sale_price": "5",
        "date": TODAY.isoformat(),
        "crop": rec["id"],
    }
    data = _push(admin, {"production_batches": [batch], "crops": [rec]})
    assert data["rejected"] == [], data


# ── suppliers ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_supplier_crear_editar_borrar_offline():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sid = str(uuid.uuid4())
    data = _push(
        admin, {"suppliers": [{"id": sid, "name": "Agro", "nit": "900000000-5", "email": "a@b.co"}]}
    )
    assert data["accepted"] == [sid]
    sup = Supplier.objects.get(pk=sid)
    assert sup.tenant == tenant and sup.version == 1

    _push(admin, {"suppliers": [{"id": sid, "phone": "300", "version": 1}]})
    sup.refresh_from_db()
    assert sup.phone == "300" and sup.version == 2

    _push(admin, {"suppliers": [{"id": sid, "version": 2, "deleted_at": "x"}]})
    sup.refresh_from_db()
    assert sup.deleted_at is not None
    assert _pull(admin, models="suppliers")["suppliers"][0]["deleted_at"] is not None


@pytest.mark.django_db
def test_supplier_cerrado_en_semilla():
    """Compras y Proveedores son de Profesional: Semilla no los empuja ni los recibe."""
    tenant, admin = _world(plan=Tenant.Plan.SEMILLA)
    _supplier(tenant)
    sid = str(uuid.uuid4())
    data = _push(admin, {"suppliers": [{"id": sid, "name": "Nuevo"}]})
    assert "plan" in _rejected(data, "suppliers")["detail"]
    assert _client(admin).get("/api/v1/finance/suppliers/").status_code == 403
    assert _pull(admin, models="suppliers")["suppliers"] == []


@pytest.mark.django_db
def test_supplier_nombre_duplicado_y_reutilizable_tras_borrar():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    old = _supplier(tenant, "Repetido")
    data = _push(admin, {"suppliers": [{"id": str(uuid.uuid4()), "name": "Repetido"}]})
    assert "name" in _rejected(data)["errors"]

    old.soft_delete()
    sid = str(uuid.uuid4())
    assert _push(admin, {"suppliers": [{"id": sid, "name": "Repetido"}]})["accepted"] == [sid]


@pytest.mark.django_db
def test_supplier_email_invalido_y_roles():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    data = _push(admin, {"suppliers": [{"id": str(uuid.uuid4()), "name": "A", "email": "no"}]})
    assert "email" in _rejected(data)["errors"]

    op = _user(tenant, User.Role.OPERATOR)
    ro = _user(tenant, User.Role.READONLY)
    sup = _supplier(tenant, "Del op")
    ok = str(uuid.uuid4())
    assert _push(op, {"suppliers": [{"id": ok, "name": "Op"}]})["accepted"] == [ok]
    data = _push(op, {"suppliers": [{"id": str(sup.pk), "version": 1, "deleted_at": "x"}]})
    assert "administrador" in _rejected(data)["detail"]
    data = _push(ro, {"suppliers": [{"id": str(uuid.uuid4()), "name": "Ro"}]})
    assert "rol" in _rejected(data)["detail"]


@pytest.mark.django_db
def test_supplier_aislamiento_y_sin_recorte_por_sede():
    tenant, _ = _world(plan=Tenant.Plan.PROFESIONAL)
    other, other_admin = _world(plan=Tenant.Plan.PROFESIONAL)
    foreign = _supplier(other, "Ajeno")
    sup = _supplier(tenant, "Propio")
    scoped = _scoped(tenant, _facility(tenant))

    assert [r["id"] for r in _pull(scoped, models="suppliers")["suppliers"]] == [str(sup.pk)]
    data = _push(scoped, {"suppliers": [{"id": str(foreign.pk), "name": "X", "version": 1}]})
    assert _rejected(data)["record"] is None
    foreign.refresh_from_db()
    assert foreign.name == "Ajeno"
    edit = _push(scoped, {"suppliers": [{"id": str(sup.pk), "notes": "n", "version": 1}]})
    assert edit["accepted"] == [str(sup.pk)]


@pytest.mark.django_db
def test_supplier_conflicto_y_reenvio():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sup = _supplier(tenant)
    Supplier.objects.filter(pk=sup.pk).update(version=5, notes="srv")
    data = _push(admin, {"suppliers": [{"id": str(sup.pk), "notes": "cli", "version": 1}]})
    assert data["conflicts"][0]["notes"] == "srv"

    rec = {"id": str(uuid.uuid4()), "name": "Una vez"}
    _push(admin, {"suppliers": [rec]})
    _push(admin, {"suppliers": [rec]})
    assert Supplier.objects.filter(tenant=tenant, name="Una vez").count() == 1


# ── purchases ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_purchase_crear_con_items_y_total():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sup = _supplier(tenant)
    supply = _supply(tenant)
    rec = _purchase_record(sup)
    rec["items"][0]["supply"] = str(supply.pk)

    data = _push(admin, {"purchases": [rec]})
    assert data["accepted"] == [rec["id"]] and data["rejected"] == []
    purchase = Purchase.objects.get(pk=rec["id"])
    assert purchase.created_by == admin and purchase.version == 1
    assert purchase.total_amount == Decimal("36.50")
    assert {str(i.pk) for i in purchase.items.all()} == {i["id"] for i in rec["items"]}
    # Igual que POST /finance/purchases/: no mueve el stock del insumo.
    supply.refresh_from_db()
    assert supply.quantity == Decimal("10.00")
    assert not StockMovement.objects.filter(supply=supply).exists()

    row = _pull(admin, models="purchases")["purchases"][0]
    assert row["total_amount"] == "36.50" and len(row["items"]) == 2
    assert {i["id"] for i in row["items"]} == {i["id"] for i in rec["items"]}
    assert row["items"][0].keys() >= {"supply", "description", "quantity", "unit_cost", "subtotal"}


@pytest.mark.django_db
def test_purchase_mismo_resultado_que_rest():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sup = _supplier(tenant)
    items = [{"description": "Sal", "quantity": "2", "unit_cost": "10.00"}]
    rest = _client(admin).post(
        "/api/v1/finance/purchases/",
        {"supplier": str(sup.pk), "date": TODAY.isoformat(), "items": items},
        format="json",
    )
    rec = _purchase_record(sup, items=[dict(items[0], id=str(uuid.uuid4()))])
    _push(admin, {"purchases": [rec]})
    assert rest.status_code == 201
    assert Purchase.objects.get(pk=rec["id"]).total_amount == Decimal(rest.json()["total_amount"])


@pytest.mark.django_db
def test_purchase_con_proveedor_nuevo_en_el_mismo_push():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sid = str(uuid.uuid4())
    rec = _purchase_record(Supplier(pk=sid))
    data = _push(admin, {"purchases": [rec], "suppliers": [{"id": sid, "name": "Recién"}]})
    assert data["rejected"] == [], data
    assert set(data["accepted"]) == {sid, rec["id"]}


@pytest.mark.django_db
def test_purchase_editar_reemplaza_items_y_conserva_ids():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sup = _supplier(tenant)
    rec = _purchase_record(sup)
    _push(admin, {"purchases": [rec]})
    keep = rec["items"][0]
    new_item = {"id": str(uuid.uuid4()), "description": "Nuevo", "quantity": "1", "unit_cost": "4"}

    data = _push(
        admin,
        {
            "purchases": [
                {"id": rec["id"], "version": 1, "status": "recibida", "items": [keep, new_item]}
            ]
        },
    )
    assert data["accepted"] == [rec["id"]], data
    purchase = Purchase.objects.get(pk=rec["id"])
    assert purchase.version == 2 and purchase.status == "recibida"
    assert {str(i.pk) for i in purchase.items.all()} == {keep["id"], new_item["id"]}
    assert purchase.total_amount == Decimal("24.00")
    assert PurchaseItem.objects.filter(tenant=tenant).count() == 2


@pytest.mark.django_db
def test_purchase_editar_sin_items_no_los_toca():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    rec = _purchase_record(_supplier(tenant))
    _push(admin, {"purchases": [rec]})
    _push(admin, {"purchases": [{"id": rec["id"], "version": 1, "notes": "ok"}]})
    purchase = Purchase.objects.get(pk=rec["id"])
    assert purchase.notes == "ok" and purchase.items.count() == 2
    assert purchase.total_amount == Decimal("36.50")


@pytest.mark.django_db
def test_purchase_validaciones_de_items():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    sup = _supplier(tenant)
    dup = str(uuid.uuid4())
    cases = {
        "vacia": _purchase_record(sup, items=[]),
        "sin_costo": _purchase_record(sup, items=[{"description": "x", "quantity": "1"}]),
        "ids_repetidos": _purchase_record(
            sup,
            items=[
                {"id": dup, "quantity": "1", "unit_cost": "1"},
                {"id": dup, "quantity": "1", "unit_cost": "1"},
            ],
        ),
        "cantidad_mala": _purchase_record(sup, items=[{"quantity": "abc", "unit_cost": "1"}]),
    }
    data = _push(admin, {"purchases": list(cases.values())})
    assert data["accepted"] == [] and len(data["rejected"]) == 4
    assert all("items" in r["errors"] for r in data["rejected"])
    assert not Purchase.objects.filter(tenant=tenant).exists()


@pytest.mark.django_db
def test_purchase_fks_de_otro_tenant_rechazadas():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    other, _ = _world(plan=Tenant.Plan.PROFESIONAL)
    foreign_sup = _supplier(other, "Ajeno")
    foreign_supply = _supply(other, "AJ")
    mine = _supplier(tenant)

    data = _push(admin, {"purchases": [_purchase_record(foreign_sup)]})
    assert "supplier" in _rejected(data)["errors"]

    rec = _purchase_record(
        mine,
        items=[{"supply": str(foreign_supply.pk), "quantity": "1", "unit_cost": "1"}],
    )
    data = _push(admin, {"purchases": [rec]})
    assert _rejected(data)["errors"]["items"]
    assert not Purchase.objects.filter(tenant=tenant).exists()


@pytest.mark.django_db
def test_purchase_id_de_item_de_otra_compra_o_tenant_rechazado():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    other, other_admin = _world(plan=Tenant.Plan.PROFESIONAL)
    foreign = _purchase_record(_supplier(other, "O"))
    _push(other_admin, {"purchases": [foreign]})
    stolen = foreign["items"][0]

    sup = _supplier(tenant)
    rec = _purchase_record(sup, items=[dict(stolen)])
    data = _push(admin, {"purchases": [rec]})
    assert "items" in _rejected(data)["errors"]
    assert PurchaseItem.objects.get(pk=stolen["id"]).tenant == other

    mine = _purchase_record(sup)
    _push(admin, {"purchases": [mine]})
    second = _purchase_record(sup, items=[dict(mine["items"][0])])
    data = _push(admin, {"purchases": [second]})
    assert "items" in _rejected(data)["errors"]


@pytest.mark.django_db
def test_purchase_reenviar_el_mismo_push_no_duplica():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    rec = _purchase_record(_supplier(tenant))
    _push(admin, {"purchases": [rec]})
    data = _push(admin, {"purchases": [rec]})
    assert data["rejected"] == [], data
    assert Purchase.objects.filter(tenant=tenant).count() == 1
    assert PurchaseItem.objects.filter(tenant=tenant).count() == 2
    assert Purchase.objects.get(pk=rec["id"]).total_amount == Decimal("36.50")


@pytest.mark.django_db
def test_purchase_borrar_conflicto_y_estado_del_borrado():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    rec = _purchase_record(_supplier(tenant))
    _push(admin, {"purchases": [rec]})
    Purchase.objects.filter(pk=rec["id"]).update(version=4)

    data = _push(admin, {"purchases": [{"id": rec["id"], "version": 1, "notes": "viejo"}]})
    assert data["conflicts"][0]["id"] == rec["id"] and len(data["conflicts"][0]["items"]) == 2
    data = _push(admin, {"purchases": [{"id": rec["id"], "version": 1, "deleted_at": "x"}]})
    assert data["accepted"] == [] and len(data["conflicts"]) == 1
    assert Purchase.objects.get(pk=rec["id"]).deleted_at is None

    _push(admin, {"purchases": [{"id": rec["id"], "version": 4, "deleted_at": "x"}]})
    purchase = Purchase.objects.get(pk=rec["id"])
    assert purchase.deleted_at is not None and purchase.version == 5
    row = _pull(admin, models="purchases")["purchases"][0]
    assert row["deleted_at"] is not None


@pytest.mark.django_db
def test_purchase_plan_y_roles():
    tenant, admin = _world(plan=Tenant.Plan.SEMILLA)
    sup = _supplier(tenant)
    rec = _purchase_record(sup)
    assert "plan" in _rejected(_push(admin, {"purchases": [rec]}), "purchases")["detail"]
    assert not Purchase.objects.filter(pk=rec["id"]).exists()
    assert _pull(admin, models="purchases")["purchases"] == []

    pro, _ = _world(plan=Tenant.Plan.PROFESIONAL)
    op = _user(pro, User.Role.OPERATOR)
    ro = _user(pro, User.Role.READONLY)
    psup = _supplier(pro)
    rec = _purchase_record(psup)
    assert _push(op, {"purchases": [rec]})["accepted"] == [rec["id"]]
    assert Purchase.objects.get(pk=rec["id"]).created_by == op
    data = _push(op, {"purchases": [{"id": rec["id"], "version": 1, "deleted_at": "x"}]})
    assert "administrador" in _rejected(data)["detail"]
    data = _push(ro, {"purchases": [_purchase_record(psup)]})
    assert "rol" in _rejected(data)["detail"]


@pytest.mark.django_db
def test_purchase_recorte_por_sede():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    a, b = _facility(tenant, "A"), _facility(tenant, "B")
    sup = _supplier(tenant)
    pa = _purchase_record(sup, facility=str(a.pk))
    pb = _purchase_record(sup, facility=str(b.pk))
    _push(admin, {"purchases": [pa, pb]})
    # Una compra anterior a la sede obligatoria: sin sede, solo en el consolidado.
    Purchase.objects.create(
        tenant=tenant, supplier=sup, date=date(2026, 1, 1), invoice_number="LEGADO-1"
    )
    scoped = _scoped(tenant, a)

    assert [r["id"] for r in _pull(scoped, models="purchases")["purchases"]] == [pa["id"]]
    assert len(_pull(admin, models="purchases")["purchases"]) == 3

    data = _push(scoped, {"purchases": [_purchase_record(sup, facility=str(b.pk))]})
    assert "facility" in _rejected(data)["errors"]
    data = _push(scoped, {"purchases": [{"id": pb["id"], "version": 1, "notes": "x"}]})
    assert "sede" in _rejected(data)["detail"]
    data = _push(scoped, {"purchases": [{"id": pb["id"], "version": 1, "deleted_at": "x"}]})
    assert "sede" in _rejected(data)["detail"]
    assert Purchase.objects.get(pk=pb["id"]).deleted_at is None
    ok = _purchase_record(sup, facility=str(a.pk))
    assert _push(scoped, {"purchases": [ok]})["accepted"] == [ok["id"]]


@pytest.mark.django_db
def test_purchase_id_de_otro_tenant():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    other, other_admin = _world(plan=Tenant.Plan.PROFESIONAL)
    foreign = _purchase_record(_supplier(other, "O"))
    _push(other_admin, {"purchases": [foreign]})
    data = _push(admin, {"purchases": [{"id": foreign["id"], "version": 1, "notes": "x"}]})
    assert _rejected(data)["record"] is None
    assert Purchase.objects.get(pk=foreign["id"]).notes == ""


# ── losses ───────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_loss_crear_editar_borrar_offline_solo_enterprise():
    tenant, admin = _world(plan=Tenant.Plan.ENTERPRISE)
    animal = _animal(tenant)
    rec = _loss_record(animal=str(animal.pk), quantity="2")

    data = _push(admin, {"losses": [rec]})
    assert data["accepted"] == [rec["id"]], data
    loss = LossRecord.objects.get(pk=rec["id"])
    assert loss.recorded_by == admin and loss.animal == animal and loss.version == 1

    _push(admin, {"losses": [{"id": rec["id"], "estimated_value": "99.00", "version": 1}]})
    loss.refresh_from_db()
    assert loss.estimated_value == Decimal("99.00") and loss.version == 2

    _push(admin, {"losses": [{"id": rec["id"], "version": 2, "deleted_at": "x"}]})
    loss.refresh_from_db()
    assert loss.deleted_at is not None
    assert _pull(admin, models="losses")["losses"][0]["deleted_at"] is not None


@pytest.mark.django_db
def test_loss_otros_planes_no_entran_ni_salen():
    tenant, admin = _world(plan=Tenant.Plan.SEMILLA)
    LossRecord.objects.create(
        tenant=tenant, cause="clima", estimated_value=Decimal("1"), occurred_at=TODAY
    )
    data = _push(admin, {"losses": [_loss_record()]})
    rej = _rejected(data)
    assert rej["detail"] == "Este módulo no está disponible en tu plan." and rej["record"] is None
    assert _client(admin).get("/api/v1/finance/losses/").status_code == 403
    assert _pull(admin)["losses"] == []


@pytest.mark.django_db
def test_loss_profesional_entra_y_sale():
    tenant, admin = _world(plan=Tenant.Plan.PROFESIONAL)
    data = _push(admin, {"losses": [_loss_record()]})
    assert data["rejected"] == [] and len(data["accepted"]) == 1
    assert _client(admin).get("/api/v1/finance/losses/").status_code == 200
    assert len(_pull(admin)["losses"]) == 1


@pytest.mark.django_db
def test_loss_validadores_y_fks_de_otro_tenant():
    tenant, admin = _world()
    other, _ = _world()
    foreign_animal = _animal(other, "AJ")
    foreign_supply = _supply(other, "AJ")
    cases = [
        _loss_record(cause="alien"),
        _loss_record(estimated_value="abc"),
        _loss_record(animal=str(foreign_animal.pk)),
        _loss_record(supply=str(foreign_supply.pk)),
    ]
    data = _push(admin, {"losses": cases})
    assert data["accepted"] == [] and len(data["rejected"]) == 4
    assert "cause" in data["rejected"][0]["errors"]
    assert "estimated_value" in data["rejected"][1]["errors"]
    assert "animal" in data["rejected"][2]["errors"]
    assert "supply" in data["rejected"][3]["errors"]


@pytest.mark.django_db
def test_loss_roles_y_reenvio():
    tenant, _ = _world()
    op = _user(tenant, User.Role.OPERATOR)
    ro = _user(tenant, User.Role.READONLY)
    rec = _loss_record()
    _push(op, {"losses": [rec]})
    _push(op, {"losses": [rec]})
    assert LossRecord.objects.filter(tenant=tenant).count() == 1
    assert LossRecord.objects.get(pk=rec["id"]).recorded_by == op
    data = _push(op, {"losses": [{"id": rec["id"], "version": 1, "deleted_at": "x"}]})
    assert "administrador" in _rejected(data)["detail"]
    data = _push(ro, {"losses": [_loss_record()]})
    assert "rol" in _rejected(data)["detail"]


@pytest.mark.django_db
def test_loss_recorte_por_sede_y_aislamiento():
    tenant, admin = _world()
    a, b = _facility(tenant, "A"), _facility(tenant, "B")
    la, lb = _loss_record(facility=str(a.pk)), _loss_record(facility=str(b.pk))
    _push(admin, {"losses": [la, lb]})
    scoped = _scoped(tenant, a)
    assert [r["id"] for r in _pull(scoped, models="losses")["losses"]] == [la["id"]]

    data = _push(scoped, {"losses": [_loss_record(facility=str(b.pk))]})
    assert "facility" in _rejected(data)["errors"]
    data = _push(scoped, {"losses": [{"id": lb["id"], "version": 1, "description": "x"}]})
    assert "sede" in _rejected(data)["detail"]

    other, other_admin = _world()
    foreign = _loss_record()
    _push(other_admin, {"losses": [foreign]})
    data = _push(admin, {"losses": [{"id": foreign["id"], "version": 1, "description": "x"}]})
    assert _rejected(data)["record"] is None
    assert LossRecord.objects.get(pk=foreign["id"]).description == "Granizada"


@pytest.mark.django_db
def test_loss_conflicto_de_version():
    tenant, admin = _world()
    rec = _loss_record()
    _push(admin, {"losses": [rec]})
    LossRecord.objects.filter(pk=rec["id"]).update(version=3, description="srv")
    data = _push(admin, {"losses": [{"id": rec["id"], "description": "cli", "version": 1}]})
    assert data["conflicts"][0]["description"] == "srv"


@pytest.mark.django_db
def test_loss_con_animal_y_lote_creados_en_el_mismo_push():
    tenant, admin = _world()
    aid = str(uuid.uuid4())
    animal = {
        "id": aid,
        "code": "A-1",
        "name": "Vaca",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2020-01-01",
        "weight_kg": "400",
        "location": "x",
        "purchase_price": "1",
    }
    loss = _loss_record(animal=aid)
    data = _push(admin, {"losses": [loss], "animals": [animal]})
    assert data["rejected"] == [], data
    assert LossRecord.objects.get(pk=loss["id"]).animal_id == uuid.UUID(aid)


# ── Respuesta y seguridad comunes ────────────────────────────────────────────


@pytest.mark.django_db
def test_push_sin_cambios_de_nombre_la_respuesta_trae_reconciled_vacio():
    tenant, admin = _world()
    data = _push(admin, {})
    assert data["reconciled"] == [] and data["accepted"] == []


@pytest.mark.django_db
def test_sync_requiere_autenticacion():
    assert APIClient().post(SYNC_URL, {"crops": []}, format="json").status_code == 401
    assert APIClient().get(SYNC_URL).status_code == 401
