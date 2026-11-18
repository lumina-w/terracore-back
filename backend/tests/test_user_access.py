"""Quién ve qué en `auth/users/` y `auth/companies/`, y el perfil propio."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Company, Tenant

USERS_URL = "/api/v1/auth/users/"
COMPANIES_URL = "/api/v1/auth/companies/"
ME_URL = "/api/v1/auth/users/me/"

DIRECTORY_FIELDS = {"id", "code", "full_name", "role", "position", "is_active", "avatar"}


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def team(db):
    tenant = Tenant.objects.create(name="Finca Equipo", plan="profesional")
    admin = User.objects.create_user(
        email="admin@equipo.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        phone="3001112233",
        documento="1032000000",
    )
    operator = User.objects.create_user(
        email="operario@equipo.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    readonly = User.objects.create_user(
        email="colaborador@equipo.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.READONLY,
    )
    vet = User.objects.create_user(
        email="vet@equipo.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
        position="Veterinario",
        full_name="Ana Vet",
    )
    Company.objects.create(
        tenant=tenant,
        owner=admin,
        nombre_legal="Finca Equipo SAS",
        nit="900123456",
        codigo_licencia="SECRETO-123",
    )
    return tenant, admin, operator, readonly, vet


class TestUserListing:
    def test_admin_gets_contact_details(self, team):
        _, admin, *_ = team

        resp = _client(admin).get(USERS_URL)

        assert resp.status_code == 200, resp.data
        row = next(u for u in resp.data["results"] if u["email"] == "admin@equipo.com")
        assert row["phone"] == "3001112233"
        assert row["documento"] == "1032000000"

    @pytest.mark.parametrize("role_index", [2, 3])
    def test_non_admin_gets_a_reduced_directory(self, team, role_index):
        user = team[role_index]

        resp = _client(user).get(USERS_URL)

        assert resp.status_code == 200, resp.data
        assert len(resp.data["results"]) == 4
        for row in resp.data["results"]:
            assert set(row) == DIRECTORY_FIELDS
        assert "admin@equipo.com" not in resp.content.decode()
        assert "3001112233" not in resp.content.decode()

    def test_position_filter_still_serves_the_vet_selector(self, team):
        _, _, operator, _, _ = team

        resp = _client(operator).get(USERS_URL, {"position": "veterinario"})

        assert resp.status_code == 200
        assert [u["full_name"] for u in resp.data["results"]] == ["Ana Vet"]

    def test_non_admin_cannot_read_a_user_detail(self, team):
        _, admin, operator, _, _ = team

        resp = _client(operator).get(f"{USERS_URL}{admin.id}/")

        assert resp.status_code == 403


class TestCompanies:
    def test_admin_can_list_companies(self, team):
        _, admin, *_ = team

        resp = _client(admin).get(COMPANIES_URL)

        assert resp.status_code == 200
        assert resp.data["results"][0]["codigo_licencia"] == "SECRETO-123"

    @pytest.mark.parametrize("role_index", [2, 3])
    def test_non_admin_cannot_list_companies(self, team, role_index):
        resp = _client(team[role_index]).get(COMPANIES_URL)

        assert resp.status_code == 403
        assert "SECRETO-123" not in resp.content.decode()


class TestMe:
    def test_exposes_must_change_password(self, team):
        _, admin, *_ = team
        admin.must_change_password = True
        admin.save(update_fields=["must_change_password"])

        resp = _client(admin).get(ME_URL)

        assert resp.status_code == 200
        assert resp.data["must_change_password"] is True

    def test_must_change_password_is_read_only(self, team):
        _, admin, *_ = team
        admin.must_change_password = True
        admin.save(update_fields=["must_change_password"])

        _client(admin).patch(ME_URL, {"must_change_password": False}, format="json")

        admin.refresh_from_db()
        assert admin.must_change_password is True

    def test_admin_patch_applies_nombre_legal(self, team):
        tenant, admin, *_ = team

        resp = _client(admin).patch(
            ME_URL,
            {
                "farm_name": "Hacienda Nueva",
                "nombre_legal": "Hacienda Nueva SAS",
                "nit": "900000999-7",
            },
            format="json",
        )

        assert resp.status_code == 200
        tenant.refresh_from_db()
        company = tenant.companies.order_by("created_at").first()
        assert tenant.name == "Hacienda Nueva"
        assert company.nombre_legal == "Hacienda Nueva SAS"
        assert company.nit == "900000999-7"

    def test_blank_nombre_legal_keeps_the_current_one(self, team):
        tenant, admin, *_ = team

        _client(admin).patch(ME_URL, {"nombre_legal": "  "}, format="json")

        assert tenant.companies.first().nombre_legal == "Finca Equipo SAS"

    def test_non_admin_cannot_change_company_data(self, team):
        tenant, _, operator, _, _ = team

        resp = _client(operator).patch(ME_URL, {"nombre_legal": "Otra SAS"}, format="json")

        assert resp.status_code == 200
        assert tenant.companies.first().nombre_legal == "Finca Equipo SAS"

    def test_too_long_nit_is_a_field_error(self, team):
        _, admin, *_ = team

        resp = _client(admin).patch(ME_URL, {"nit": "9" * 31}, format="json")

        assert resp.status_code == 400
        assert "nit" in resp.json()["errors"]


class TestCreateUser:
    def test_date_joined_from_the_invite_form_is_stored(self, team):
        _, admin, *_ = team

        resp = _client(admin).post(
            USERS_URL,
            {
                "full_name": "Nuevo Operario",
                "email": "nuevo@equipo.com",
                "role": "operator",
                "phone": "+57 3001234567",
                "position": "Operario",
                "documento_tipo": "CC",
                "documento": "1032000000",
                "date_joined": "2026-01-15",
            },
            format="json",
        )

        assert resp.status_code == 201
        assert resp.data["invitation_sent"] in (True, False)
        assert resp.data["user"]["date_joined"].startswith("2026-01-15")


class TestUpdateUserRequiredFields:
    @pytest.mark.parametrize(
        "field", ["full_name", "phone", "position", "documento_tipo", "documento"]
    )
    def test_blanking_a_required_field_is_rejected(self, team, field):
        _, admin, _, _, vet = team

        resp = _client(admin).patch(f"{USERS_URL}{vet.id}/", {field: "  "}, format="json")

        assert resp.status_code == 400
        assert field in resp.data["errors"]

    def test_legacy_user_with_empty_profile_can_still_be_deactivated(self, team):
        _, admin, operator, *_ = team

        resp = _client(admin).patch(
            f"{USERS_URL}{operator.id}/", {"is_active": False}, format="json"
        )

        assert resp.status_code == 200
        operator.refresh_from_db()
        assert operator.is_active is False


class TestColaboradorOnSemilla:
    @pytest.fixture
    def semilla(self, db):
        tenant = Tenant.objects.create(name="Finca Semilla", plan="semilla")
        admin = User.objects.create_user(
            email="admin@semilla.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
        )
        return tenant, admin

    # Checks a field the test client would otherwise fill in.
    @pytest.mark.no_default_costs
    def test_create_without_role_does_not_make_a_colaborador(self, semilla):
        _, admin = semilla

        resp = _client(admin).post(
            USERS_URL, {"full_name": "Sin Rol", "email": "sinrol@semilla.com"}, format="json"
        )

        assert resp.status_code == 400
        assert "role" in resp.json()["errors"]
        assert not User.objects.filter(email="sinrol@semilla.com").exists()

    def test_existing_colaborador_can_be_edited_resending_its_role(self, semilla):
        tenant, admin = semilla
        colaborador = User.objects.create_user(
            email="colab@semilla.com", password="pass1234", tenant=tenant, role=User.Role.READONLY
        )

        resp = _client(admin).patch(
            f"{USERS_URL}{colaborador.id}/",
            {"full_name": "Colaborador Editado", "role": "readonly"},
            format="json",
        )

        assert resp.status_code == 200
        colaborador.refresh_from_db()
        assert colaborador.full_name == "Colaborador Editado"

    def test_changing_a_role_to_colaborador_is_still_rejected(self, semilla):
        tenant, admin = semilla
        operario = User.objects.create_user(
            email="op@semilla.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
        )

        resp = _client(admin).patch(
            f"{USERS_URL}{operario.id}/", {"role": "readonly"}, format="json"
        )

        assert resp.status_code == 400
