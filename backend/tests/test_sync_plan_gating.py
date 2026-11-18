"""El pull de `/sync/` respeta el plan igual que el push y que el REST.

`tools` es un módulo Profesional+ (`IsProfessionalOrEnterprise` en
`ToolViewSet`). El push ya lo rechazaba para Semilla, pero el pull entregaba las
herramientas del tenant a cualquier plan. Aquí se fija que:

- el pull de un plan sin acceso trae `tools` vacío (la clave sigue, sin error y
  sin paginación), y el resto de los modelos no cambia;
- Profesional y Enterprise las reciben, y el corte coincide con el del REST;
- al subir de plan el pull siguiente las entrega, aunque el cliente ya haya
  avanzado su `last_sync` mientras el módulo estaba cerrado;
- el push sigue rechazándolas para Semilla.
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
from billing.services import activate_license
from core.models import Tenant
from inventory.models import Tool

SYNC_URL = "/api/v1/sync/"
TOOLS_URL = "/api/v1/inventory/tools/"

SEMILLA = Tenant.Plan.SEMILLA
PROFESIONAL = Tenant.Plan.PROFESIONAL
ENTERPRISE = Tenant.Plan.ENTERPRISE
PAID_PLANS = [PROFESIONAL, ENTERPRISE]
ALL_PLANS = [SEMILLA, PROFESIONAL, ENTERPRISE]


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


def _tenant_with_admin(plan, name="Finca"):
    tenant = Tenant.objects.create(name=f"{name} {plan}", plan=plan)
    admin = User.objects.create_user(
        email=f"admin-{uuid.uuid4().hex[:8]}@plangate.test",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, admin


def _tool(tenant, name="Pala", **kwargs):
    return Tool.objects.create(tenant=tenant, name=name, **kwargs)


def _backdate(*objs, hours=1):
    """Deja la fila como si un pull anterior ya la hubiera entregado."""
    past = timezone.now() - timedelta(hours=hours)
    for obj in objs:
        type(obj).objects.filter(pk=obj.pk).update(updated_at=past)


def _pull(user, **params):
    resp = _client(user).get(SYNC_URL, params)
    assert resp.status_code == 200, resp.content
    return resp.json()


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _tool_ids(data):
    return {row["id"] for row in data["tools"]}


def _animal(tenant, code="A1"):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name="Vaca",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )


# ── Pull: plan sin acceso ────────────────────────────────────────────────────


@pytest.mark.django_db
def test_pull_semilla_devuelve_tools_vacio_aunque_haya_herramientas():
    tenant, admin = _tenant_with_admin(SEMILLA)
    _tool(tenant, "Pala")
    _tool(tenant, "Azadón")
    borrada = _tool(tenant, "Machete")
    borrada.soft_delete()

    data = _pull(admin)

    assert data["tools"] == []
    assert "tools_has_more" not in data
    assert "tools_cursor" not in data


@pytest.mark.django_db
def test_pull_semilla_no_cambia_el_resto_de_los_modelos():
    tenant, admin = _tenant_with_admin(SEMILLA)
    _tool(tenant)
    animal = _animal(tenant)

    data = _pull(admin)

    assert set(data) == {
        "server_timestamp",
        "facility_scope",
        "facilities",
        "locations",
        "animals",
        "crops",
        "supplies",
        "tools",
        "tool_maintenances",
        "suppliers",
        "production_batches",
        "batch_movements",
        "vaccine_records",
        "purchases",
        "workers",
        "sales",
        "expenses",
        "work_logs",
        "payments",
        "losses",
    }
    assert [row["id"] for row in data["animals"]] == [str(animal.pk)]


@pytest.mark.django_db
def test_pull_semilla_pidiendo_solo_tools_responde_200_vacio():
    tenant, admin = _tenant_with_admin(SEMILLA)
    _tool(tenant)

    data = _pull(admin, models="tools")

    assert set(data) == {"server_timestamp", "facility_scope", "tools"}
    assert data["tools"] == []


@pytest.mark.django_db
def test_pull_semilla_no_pagina_tools(monkeypatch):
    monkeypatch.setattr("sync.services.PAGE_SIZE", 2)
    tenant, admin = _tenant_with_admin(SEMILLA)
    for n in range(3):
        _tool(tenant, f"Herramienta {n}")

    data = _pull(admin)

    assert data["tools"] == []
    assert "tools_has_more" not in data
    assert "tools_cursor" not in data


@pytest.mark.django_db
def test_pull_semilla_ignora_un_cursor_de_tools_que_traia_de_antes():
    """Un dispositivo que estaba a media página cuando el plan bajó no recibe
    error ni filas: el módulo está cerrado y el pull sigue."""
    from sync.services import encode_cursor

    tenant, admin = _tenant_with_admin(SEMILLA)
    tool = _tool(tenant)

    data = _pull(admin, models="tools", tools_cursor=encode_cursor(tool))

    assert data["tools"] == []


# ── Pull: planes con acceso, y paridad con el REST ───────────────────────────


@pytest.mark.django_db
@pytest.mark.parametrize("plan", PAID_PLANS)
def test_pull_profesional_y_enterprise_reciben_sus_herramientas(plan):
    tenant, admin = _tenant_with_admin(plan)
    pala = _tool(tenant, "Pala")
    azadon = _tool(tenant, "Azadón")
    otro, _ = _tenant_with_admin(plan, name="Otra")
    ajena = _tool(otro, "Ajena")

    data = _pull(admin)

    assert _tool_ids(data) == {str(pala.pk), str(azadon.pk)}
    assert str(ajena.pk) not in _tool_ids(data)


@pytest.mark.django_db
@pytest.mark.parametrize("plan", ALL_PLANS)
def test_el_pull_coincide_con_el_corte_del_rest(plan):
    """Una sola regla: el plan que abre `/inventory/tools/` es el que abre las
    herramientas del pull."""
    tenant, admin = _tenant_with_admin(plan)
    tool = _tool(tenant)

    rest_open = _client(admin).get(TOOLS_URL).status_code == 200
    pulled = str(tool.pk) in _tool_ids(_pull(admin))

    assert pulled is rest_open
    assert rest_open is (plan in PAID_PLANS)


@pytest.mark.django_db
def test_pull_incremental_de_un_plan_pago_sigue_filtrando_por_last_sync():
    tenant, admin = _tenant_with_admin(PROFESIONAL)
    vieja = _tool(tenant, "Vieja")
    _backdate(vieja, hours=2)
    nueva = _tool(tenant, "Nueva")
    since = (timezone.now() - timedelta(hours=1)).isoformat()

    data = _pull(admin, last_sync=since)

    assert _tool_ids(data) == {str(nueva.pk)}


# ── Subida de plan: el pull siguiente las trae ───────────────────────────────


def _upgrade_with_save(tenant, plan):
    tenant.plan = plan
    tenant.save()


def _upgrade_with_update_fields(tenant, plan):
    tenant.plan = plan
    tenant.save(update_fields=["plan"])


def _upgrade_by_activating_a_license(tenant, plan):
    activate_license(tenant, plan)


UPGRADE_PATHS = [
    pytest.param(_upgrade_with_save, id="save"),
    pytest.param(_upgrade_with_update_fields, id="save-update_fields"),
    pytest.param(_upgrade_by_activating_a_license, id="activate_license"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("upgrade", UPGRADE_PATHS)
@pytest.mark.parametrize("new_plan", PAID_PLANS)
def test_al_subir_de_plan_el_pull_siguiente_trae_las_herramientas(upgrade, new_plan):
    """El cliente ya avanzó su `last_sync` mientras el módulo estaba cerrado: las
    herramientas quedaron atrás de ese corte y sin la re-entrega no volverían."""
    tenant, admin = _tenant_with_admin(SEMILLA)
    pala = _tool(tenant, "Pala")
    azadon = _tool(tenant, "Azadón")
    _backdate(pala, azadon)

    before = _pull(admin)
    assert before["tools"] == []
    last_sync = before["server_timestamp"]
    assert _tool_ids(_pull(admin, last_sync=last_sync)) == set()

    tenant.refresh_from_db()
    upgrade(tenant, new_plan)

    after = _pull(admin, last_sync=last_sync)
    assert _tool_ids(after) == {str(pala.pk), str(azadon.pk)}
    # Y un dispositivo nuevo, sin last_sync, las recibe de todos modos.
    assert _tool_ids(_pull(admin)) == {str(pala.pk), str(azadon.pk)}


@pytest.mark.django_db
def test_la_re_entrega_no_sube_version_ni_toca_otros_modelos_ni_otros_tenants():
    tenant, admin = _tenant_with_admin(SEMILLA)
    otro, _ = _tenant_with_admin(SEMILLA, name="Otra")
    pala = _tool(tenant, "Pala")
    ajena = _tool(otro, "Ajena")
    animal = _animal(tenant)
    _backdate(pala, ajena, animal)
    version = Tool.objects.get(pk=pala.pk).version
    ajena_updated = Tool.objects.get(pk=ajena.pk).updated_at
    animal_updated = Animal.objects.get(pk=animal.pk).updated_at

    tenant.plan = PROFESIONAL
    tenant.save(update_fields=["plan"])

    pala.refresh_from_db()
    assert pala.version == version
    assert pala.updated_at > timezone.now() - timedelta(minutes=5)
    # Solo el módulo que el plan abrió, y solo el tenant que cambió de plan.
    assert Tool.objects.get(pk=ajena.pk).updated_at == ajena_updated
    assert Animal.objects.get(pk=animal.pk).updated_at == animal_updated


def _assert_tool_not_redelivered(tenant, change):
    tool = _tool(tenant)
    _backdate(tool)
    stamp = Tool.objects.get(pk=tool.pk).updated_at

    change(tenant)

    assert Tool.objects.get(pk=tool.pk).updated_at == stamp


@pytest.mark.django_db
def test_de_profesional_a_enterprise_no_re_entrega():
    tenant, _ = _tenant_with_admin(PROFESIONAL)

    def change(t):
        t.plan = ENTERPRISE
        t.save(update_fields=["plan"])

    _assert_tool_not_redelivered(tenant, change)


@pytest.mark.django_db
def test_una_bajada_de_plan_no_re_entrega_y_cierra_el_pull():
    tenant, admin = _tenant_with_admin(PROFESIONAL)

    def change(t):
        t.plan = SEMILLA
        t.save()

    _assert_tool_not_redelivered(tenant, change)
    assert _pull(admin)["tools"] == []


@pytest.mark.django_db
@pytest.mark.parametrize("plan", ALL_PLANS)
def test_guardar_el_tenant_sin_cambiar_el_plan_no_re_entrega(plan):
    tenant, _ = _tenant_with_admin(plan)

    def change(t):
        t.name = "Otro nombre"
        t.save()
        t.save(update_fields=["name"])
        t.save(update_fields=["plan"])

    _assert_tool_not_redelivered(tenant, change)


@pytest.mark.django_db
def test_activar_una_licencia_del_mismo_plan_no_re_entrega():
    tenant, _ = _tenant_with_admin(PROFESIONAL)

    _assert_tool_not_redelivered(tenant, lambda t: activate_license(t, PROFESIONAL))


@pytest.mark.django_db
def test_crear_un_tenant_directamente_en_profesional_no_falla():
    tenant, admin = _tenant_with_admin(PROFESIONAL)

    assert _pull(admin)["tools"] == []
    assert tenant.plan == PROFESIONAL


# ── Push: sigue rechazando tools en Semilla ──────────────────────────────────

PLAN_MESSAGE = "Este módulo no está disponible en tu plan."


def _rejected(data, record_id):
    return next(item for item in data["rejected"] if item["id"] == str(record_id))


@pytest.mark.django_db
def test_el_push_sigue_rechazando_herramientas_en_semilla():
    tenant, admin = _tenant_with_admin(SEMILLA)
    existing = _tool(tenant, "Pala")
    new_id = uuid.uuid4()

    data = _push(
        admin,
        tools=[
            {"id": str(new_id), "name": "Nueva", "condition": "bueno"},
            {"id": str(existing.pk), "name": "Cambiada", "version": 1},
        ],
    )

    assert data["accepted"] == []
    assert data["conflicts"] == []
    assert _rejected(data, new_id)["detail"] == PLAN_MESSAGE
    assert _rejected(data, existing.pk)["detail"] == PLAN_MESSAGE
    assert not Tool.objects.filter(pk=new_id).exists()
    existing.refresh_from_db()
    assert existing.name == "Pala"


@pytest.mark.django_db
def test_el_push_sigue_rechazando_borrar_herramientas_en_semilla():
    tenant, admin = _tenant_with_admin(SEMILLA)
    existing = _tool(tenant, "Pala")

    data = _push(
        admin,
        tools=[{"id": str(existing.pk), "deleted_at": timezone.now().isoformat(), "version": 1}],
    )

    assert data["accepted"] == []
    assert _rejected(data, existing.pk)["detail"] == PLAN_MESSAGE
    existing.refresh_from_db()
    assert existing.deleted_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("plan", PAID_PLANS)
def test_el_push_de_herramientas_sigue_aceptado_en_planes_pagos(plan):
    _, admin = _tenant_with_admin(plan)
    new_id = uuid.uuid4()

    data = _push(admin, tools=[{"id": str(new_id), "name": "Nueva", "condition": "bueno"}])

    assert data["accepted"] == [str(new_id)]
