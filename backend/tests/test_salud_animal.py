"""Salud Animal: Vacuna catalog, RegistroVacunacion (historial), DosisVacunacion (programadas)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import RegistroVacunacion, Vacuna

VACUNAS_URL = "/api/v1/salud-animal/vacunas/"
VACUNACIONES_URL = "/api/v1/salud-animal/vacunaciones/"
DOSIS_URL = "/api/v1/salud-animal/dosis/"

# Every test here goes through HTTP, and the three routes were unregistered from
# config/api_router.py because nothing in the product consumed them. The file is
# kept instead of deleted: it is the coverage that comes back for free if that
# call is reversed, and it is the spec of the behaviour to port if any of it is
# ever folded into VaccineRecord. Deleting the line below re-runs all of it.
pytestmark = pytest.mark.skip(
    reason="Deprecated subsystem: the salud-animal routes are no longer registered."
)


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _make_tenant_user(email_prefix, farm_name):
    tenant = Tenant.objects.create(name=farm_name)
    user = User.objects.create_user(
        email=f"{email_prefix}@test.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _make_animal(tenant, code="A001", name="Vaca1"):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=name,
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("2000000.00"),
    )


def _make_vacuna(tenant, nombre="VacTest"):
    return Vacuna.objects.create(tenant=tenant, nombre=nombre)


def _registro_payload(animal_id, vacuna_id, **overrides):
    payload = {
        "animal": str(animal_id),
        "vacuna": str(vacuna_id),
        "fecha_aplicacion": str(timezone.localdate()),
        "lote": "L001",
        "observaciones": "Sin novedad",
    }
    payload.update(overrides)
    return payload


def _dosis_payload(animal_id, vacuna_id, **overrides):
    payload = {
        "animal": str(animal_id),
        "vacuna": str(vacuna_id),
        "fecha_programada": str(timezone.localdate() + timedelta(days=30)),
        "tipo_dosis": "primera",
        "estado": "programada",
    }
    payload.update(overrides)
    return payload


# ── Vacuna catalog CRUD ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestVacunaCRUD:
    def test_create_vacuna_returns_201(self):
        tenant, user = _make_tenant_user("admin1", "FarmA")
        resp = _client(user).post(
            VACUNAS_URL, {"nombre": "Aftosa", "descripcion": "Fiebre aftosa"}, format="json"
        )
        assert resp.status_code == 201
        assert resp.data["nombre"] == "Aftosa"

    def test_list_returns_own_vacunas(self):
        tenant, user = _make_tenant_user("admin2", "FarmB")
        _make_vacuna(tenant, "Vac1")
        _make_vacuna(tenant, "Vac2")
        resp = _client(user).get(VACUNAS_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 2

    def test_other_tenant_vacunas_not_visible(self):
        tenant_a, user_a = _make_tenant_user("a3", "FarmA3")
        tenant_b, user_b = _make_tenant_user("b3", "FarmB3")
        _make_vacuna(tenant_a, "VacA")
        resp = _client(user_b).get(VACUNAS_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 0

    def test_update_vacuna_returns_200(self):
        tenant, user = _make_tenant_user("admin4", "FarmD")
        v = _make_vacuna(tenant, "OldName")
        resp = _client(user).patch(f"{VACUNAS_URL}{v.id}/", {"nombre": "NewName"}, format="json")
        assert resp.status_code == 200
        assert resp.data["nombre"] == "NewName"

    def test_delete_vacuna_returns_204(self):
        tenant, user = _make_tenant_user("admin5", "FarmE")
        v = _make_vacuna(tenant)
        resp = _client(user).delete(f"{VACUNAS_URL}{v.id}/")
        assert resp.status_code == 204

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(VACUNAS_URL).status_code == 401


# ── RegistroVacunacion CRUD ────────────────────────────────────────────────────


@pytest.mark.django_db
class TestRegistroVacunacion:
    def test_create_registro_returns_201(self):
        tenant, user = _make_tenant_user("rv1", "FarmRV1")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        resp = _client(user).post(
            VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id), format="json"
        )
        assert resp.status_code == 201
        assert "id" in resp.data

    def test_list_returns_own_registros(self):
        tenant, user = _make_tenant_user("rv2", "FarmRV2")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        c.post(VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id), format="json")
        c.post(
            VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id, lote="L002"), format="json"
        )
        resp = c.get(VACUNACIONES_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 2

    def test_filter_by_animal_id(self):
        tenant, user = _make_tenant_user("rv3", "FarmRV3")
        animal1 = _make_animal(tenant, "A001", "Vaca1")
        animal2 = _make_animal(tenant, "A002", "Vaca2")
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        c.post(VACUNACIONES_URL, _registro_payload(animal1.id, vacuna.id), format="json")
        c.post(VACUNACIONES_URL, _registro_payload(animal2.id, vacuna.id), format="json")
        resp = c.get(VACUNACIONES_URL, {"animal_id": str(animal1.id)})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert str(resp.data[0]["animal"]) == str(animal1.id)

    def test_future_fecha_aplicacion_returns_400(self):
        tenant, user = _make_tenant_user("rv4", "FarmRV4")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        future = str(timezone.localdate() + timedelta(days=1))
        resp = _client(user).post(
            VACUNACIONES_URL,
            _registro_payload(animal.id, vacuna.id, fecha_aplicacion=future),
            format="json",
        )
        assert resp.status_code == 400

    def test_cross_tenant_animal_returns_400(self):
        tenant_a, user_a = _make_tenant_user("rva", "FarmRVA")
        tenant_b, _ = _make_tenant_user("rvb", "FarmRVB")
        animal_b = _make_animal(tenant_b, "B001", "VacaB")
        vacuna_a = _make_vacuna(tenant_a)
        resp = _client(user_a).post(
            VACUNACIONES_URL,
            _registro_payload(animal_b.id, vacuna_a.id),
            format="json",
        )
        assert resp.status_code == 400

    def test_cross_tenant_vacuna_returns_400(self):
        tenant_a, user_a = _make_tenant_user("rvc", "FarmRVC")
        tenant_b, _ = _make_tenant_user("rvd", "FarmRVD")
        animal_a = _make_animal(tenant_a)
        vacuna_b = _make_vacuna(tenant_b, "VacB")
        resp = _client(user_a).post(
            VACUNACIONES_URL,
            _registro_payload(animal_a.id, vacuna_b.id),
            format="json",
        )
        assert resp.status_code == 400

    def test_delete_registro_returns_204(self):
        tenant, user = _make_tenant_user("rv5", "FarmRV5")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id), format="json")
        assert create.status_code == 201
        resp = c.delete(f"{VACUNACIONES_URL}{create.data['id']}/")
        assert resp.status_code == 204

    def test_tenant_isolation_list(self):
        tenant_a, user_a = _make_tenant_user("rti1", "FarmTI1")
        tenant_b, user_b = _make_tenant_user("rti2", "FarmTI2")
        animal_a = _make_animal(tenant_a)
        vacuna_a = _make_vacuna(tenant_a)
        _client(user_a).post(
            VACUNACIONES_URL, _registro_payload(animal_a.id, vacuna_a.id), format="json"
        )
        resp = _client(user_b).get(VACUNACIONES_URL)
        assert len(resp.data) == 0

    def test_patch_within_5_min_returns_200(self):
        tenant, user = _make_tenant_user("rv6", "FarmRV6")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id), format="json")
        assert create.status_code == 201
        resp = c.patch(f"{VACUNACIONES_URL}{create.data['id']}/", {"lote": "L999"}, format="json")
        assert resp.status_code == 200
        assert resp.data["lote"] == "L999"

    def test_patch_after_10_min_returns_403_for_operator(self):
        from datetime import timedelta

        from django.utils import timezone

        tenant, _ = _make_tenant_user("rv7", "FarmRV7")
        operator = User.objects.create_user(
            email="op_rv7@test.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        # Admin creates the record (operators can create)
        c_op = _client(operator)
        create = c_op.post(VACUNACIONES_URL, _registro_payload(animal.id, vacuna.id), format="json")
        assert create.status_code == 201

        RegistroVacunacion.objects.filter(pk=create.data["id"]).update(
            created_at=timezone.now() - timedelta(minutes=11)
        )

        resp = c_op.patch(
            f"{VACUNACIONES_URL}{create.data['id']}/", {"lote": "L999"}, format="json"
        )
        assert resp.status_code == 403
        assert "Ventana de edición cerrada" in str(resp.data)

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(VACUNACIONES_URL).status_code == 401


# ── DosisVacunacion CRUD ───────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDosisVacunacion:
    def test_create_dosis_returns_201(self):
        tenant, user = _make_tenant_user("dv1", "FarmDV1")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        resp = _client(user).post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        assert resp.status_code == 201
        assert resp.data["estado"] == "programada"

    def test_list_returns_own_dosis(self):
        tenant, user = _make_tenant_user("dv2", "FarmDV2")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        c.post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        c.post(
            DOSIS_URL, _dosis_payload(animal.id, vacuna.id, tipo_dosis="refuerzo"), format="json"
        )
        resp = c.get(DOSIS_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 2

    def test_filter_by_date_range(self):
        tenant, user = _make_tenant_user("dv3", "FarmDV3")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        today = timezone.localdate()
        c = _client(user)
        c.post(
            DOSIS_URL,
            _dosis_payload(animal.id, vacuna.id, fecha_programada=str(today + timedelta(days=10))),
            format="json",
        )
        c.post(
            DOSIS_URL,
            _dosis_payload(animal.id, vacuna.id, fecha_programada=str(today + timedelta(days=60))),
            format="json",
        )
        resp = c.get(DOSIS_URL, {"fecha_hasta": str(today + timedelta(days=30))})
        assert resp.status_code == 200
        assert len(resp.data) == 1

    def test_patch_estado_returns_200(self):
        tenant, user = _make_tenant_user("dv4", "FarmDV4")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        resp = c.patch(f"{DOSIS_URL}{create.data['id']}/", {"estado": "aplicada"}, format="json")
        assert resp.status_code == 200
        assert resp.data["estado"] == "aplicada"

    def test_delete_programada_returns_204(self):
        tenant, user = _make_tenant_user("dv5", "FarmDV5")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        assert create.status_code == 201
        resp = c.delete(f"{DOSIS_URL}{create.data['id']}/")
        assert resp.status_code == 204

    def test_delete_aplicada_returns_400(self):
        tenant, user = _make_tenant_user("dv6", "FarmDV6")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        c.patch(f"{DOSIS_URL}{create.data['id']}/", {"estado": "aplicada"}, format="json")
        resp = c.delete(f"{DOSIS_URL}{create.data['id']}/")
        assert resp.status_code == 400

    def test_cross_tenant_animal_returns_400(self):
        tenant_a, user_a = _make_tenant_user("dva", "FarmDVA")
        tenant_b, _ = _make_tenant_user("dvb", "FarmDVB")
        animal_b = _make_animal(tenant_b, "B001", "VacaB")
        vacuna_a = _make_vacuna(tenant_a)
        resp = _client(user_a).post(
            DOSIS_URL,
            _dosis_payload(animal_b.id, vacuna_a.id),
            format="json",
        )
        assert resp.status_code == 400

    def test_filter_by_estado(self):
        tenant, user = _make_tenant_user("dv7", "FarmDV7")
        animal = _make_animal(tenant)
        vacuna = _make_vacuna(tenant)
        c = _client(user)
        create = c.post(DOSIS_URL, _dosis_payload(animal.id, vacuna.id), format="json")
        c.post(
            DOSIS_URL, _dosis_payload(animal.id, vacuna.id, tipo_dosis="refuerzo"), format="json"
        )
        c.patch(f"{DOSIS_URL}{create.data['id']}/", {"estado": "aplicada"}, format="json")
        resp = c.get(DOSIS_URL, {"estado": "programada"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["estado"] == "programada"

    def test_tenant_isolation_list(self):
        tenant_a, user_a = _make_tenant_user("dti1", "FarmDTI1")
        tenant_b, user_b = _make_tenant_user("dti2", "FarmDTI2")
        animal_a = _make_animal(tenant_a)
        vacuna_a = _make_vacuna(tenant_a)
        _client(user_a).post(DOSIS_URL, _dosis_payload(animal_a.id, vacuna_a.id), format="json")
        resp = _client(user_b).get(DOSIS_URL)
        assert len(resp.data) == 0

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(DOSIS_URL).status_code == 401
