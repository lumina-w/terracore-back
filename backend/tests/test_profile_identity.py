"""Tipo de documento, teléfono con indicativo, tildes, perfil de Google y sesión."""

from datetime import timedelta
from unittest.mock import patch

import pytest
import requests
from django.conf import settings as dj_settings
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import normalize_google_phone, split_e164
from core.models import Company, Tenant
from tests.auth_helpers import refresh_of

REGISTER_URL = "/api/v1/auth/register/"
ME_URL = "/api/v1/auth/users/me/"
USERS_URL = "/api/v1/auth/users/"
GOOGLE_URL = "/api/v1/auth/google/"
OUR_CLIENT = "terracore.apps.googleusercontent.com"

BASE = {
    "email": "nuevo@test.com",
    "password": "ValidPass1!",
    "full_name": "José Ángel Muñoz",
    "farm_name": "Peñuela & Hijos S.A.S.",
}


def _register(**extra):
    return APIClient().post(REGISTER_URL, {**BASE, **extra}, format="json")


@pytest.mark.django_db
class TestRegisterDocumento:
    def test_cc_valid(self, mailoutbox):
        resp = _register(documento_tipo="CC", documento="1020304050")
        assert resp.status_code == 201
        user = User.objects.get(email="nuevo@test.com")
        assert (user.documento_tipo, user.documento) == ("CC", "1020304050")

    def test_ce_valid_alphanumeric(self, mailoutbox):
        assert _register(documento_tipo="CE", documento="AB12345").status_code == 201

    def test_documento_without_tipo_is_rejected(self):
        resp = _register(documento="1020304050")
        assert resp.status_code == 400
        assert "documento_tipo" in resp.data["errors"]

    @pytest.mark.parametrize("doc", ["1234", "1234567890123", "12a45678", "123-456-78"])
    def test_cc_invalid(self, doc):
        resp = _register(documento_tipo="CC", documento=doc)
        assert resp.status_code == 400
        assert "documento" in resp.data["errors"]

    @pytest.mark.parametrize("doc", ["abc", "ABCDEFGHIJKLMNOP", "AB-1234", "AB 1234"])
    def test_ce_invalid(self, doc):
        resp = _register(documento_tipo="CE", documento=doc)
        assert resp.status_code == 400
        assert "documento" in resp.data["errors"]

    def test_invalid_tipo(self):
        resp = _register(documento_tipo="TI", documento="1020304050")
        assert resp.status_code == 400
        assert "documento_tipo" in resp.data["errors"]

    def test_tipo_without_documento_is_ok(self, mailoutbox):
        assert _register(documento_tipo="CC").status_code == 201

    def test_duplicate_does_not_leak_tenant(self, mailoutbox):
        tenant = Tenant.objects.create(name="Secreta SAS")
        User.objects.create_user(
            email="x@t.com", password="p", tenant=tenant, documento="1020304050"
        )
        resp = _register(documento_tipo="CC", documento="1020304050")
        assert resp.status_code == 400
        assert "Secreta" not in str(resp.data)


@pytest.mark.django_db
class TestRegisterPhone:
    def test_valid_phone(self, mailoutbox):
        assert _register(phone="+57 3001234567").status_code == 201
        assert User.objects.get(email="nuevo@test.com").phone == "+57 3001234567"

    @pytest.mark.parametrize(
        "phone",
        [
            "3001234567",
            "+573001234567",
            "+57 300 123 4567",
            "+5712 3001234567",
            "+57 12345",
            "+57 abc12345",
        ],
    )
    def test_invalid_phone(self, phone):
        resp = _register(phone=phone)
        assert resp.status_code == 400
        assert "phone" in resp.data["errors"]

    def test_blank_phone_ok(self, mailoutbox):
        assert _register(phone="").status_code == 201


@pytest.mark.django_db
class TestAccents:
    def test_register_with_accents_and_company_fields(self, mailoutbox):
        resp = _register(
            position="Gerente de Producción",
            nombre_legal="Peñuela & Hijos S.A.S.",
            company_direction="Cra 45 # 12-30, Medellín",
        )
        assert resp.status_code == 201
        user = User.objects.get(email="nuevo@test.com")
        assert user.full_name == "José Ángel Muñoz"
        assert user.position == "Gerente de Producción"
        assert user.tenant.name == "Peñuela & Hijos S.A.S."
        company = Company.objects.get(tenant=user.tenant)
        assert company.direction == "Cra 45 # 12-30, Medellín"

    def test_apostrophe_hyphen_dot_and_combining_marks(self, mailoutbox):
        assert _register(full_name="D'Angelo Pérez-Núñez Jr.").status_code == 201
        assert _register(email="b@test.com", full_name="José Peña").status_code == 201

    @pytest.mark.parametrize(
        "field,value",
        [
            ("full_name", "<script>alert(1)</script>"),
            ("full_name", "Ana 123"),
            ("farm_name", "Finca {{7*7}}"),
            ("farm_name", '<img src=x onerror="a()">'),
            ("position", "Jefe; DROP TABLE"),
            ("company_direction", "Calle 1 <b>"),
            ("nombre_legal", "Empresa\nlinea"),
        ],
    )
    def test_injection_characters_rejected(self, field, value):
        resp = _register(**{field: value})
        assert resp.status_code == 400
        assert field in resp.data["errors"]


@pytest.mark.django_db
class TestMeAndInvite:
    def test_me_returns_documento_tipo(self, auth_client):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(
            email="a@t.com", password="p", tenant=tenant, role="admin", documento_tipo="CE"
        )
        resp = auth_client(user).get(ME_URL)
        assert resp.status_code == 200
        assert resp.data["documento_tipo"] == "CE"

    def test_patch_me_valid_and_accents(self, auth_client):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(email="a@t.com", password="p", tenant=tenant, role="admin")
        resp = auth_client(user).patch(
            ME_URL,
            {
                "full_name": "José Ángel Muñoz",
                "position": "Gerente de Producción",
                "phone": "+57 3001234567",
                "documento_tipo": "CC",
                "documento": "1020304050",
                "farm_name": "Peñuela & Hijos S.A.S.",
                "company_direction": "Cra 45 # 12-30, Medellín",
                "nombre_legal": "Peñuela & Hijos S.A.S.",
            },
            format="json",
        )
        assert resp.status_code == 200, resp.data
        assert resp.data["documento_tipo"] == "CC"
        assert resp.data["phone"] == "+57 3001234567"

    @pytest.mark.parametrize(
        "payload,field",
        [
            ({"phone": "3001234567"}, "phone"),
            ({"documento_tipo": "CC", "documento": "12ab"}, "documento"),
            ({"documento_tipo": "CE", "documento": "AB-12"}, "documento"),
            ({"full_name": "<b>x</b>"}, "full_name"),
            ({"farm_name": "Finca <x>"}, "farm_name"),
        ],
    )
    def test_patch_me_invalid(self, auth_client, payload, field):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(email="a@t.com", password="p", tenant=tenant, role="admin")
        resp = auth_client(user).patch(ME_URL, payload, format="json")
        assert resp.status_code == 400
        assert field in resp.data["errors"]

    def test_legacy_phone_does_not_break_other_edits(self, auth_client):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(
            email="a@t.com",
            password="p",
            tenant=tenant,
            role="admin",
            phone="300 123 4567",
            documento="123",
        )
        client = auth_client(user)
        assert client.get(ME_URL).status_code == 200
        resp = client.patch(ME_URL, {"position": "Operario"}, format="json")
        assert resp.status_code == 200
        # El formulario reenvía todo: el teléfono y el documento heredados no cambian.
        resp = client.patch(
            ME_URL, {"phone": "300 123 4567", "documento": "123", "position": "Jefe"}, format="json"
        )
        assert resp.status_code == 200
        resp = client.patch(ME_URL, {"phone": "300 999 9999"}, format="json")
        assert resp.status_code == 400

    def test_admin_invites_with_documento_tipo_and_accents(self, auth_client, mailoutbox):
        tenant = Tenant.objects.create(name="T", plan="profesional")
        admin = User.objects.create_user(email="a@t.com", password="p", tenant=tenant, role="admin")
        resp = auth_client(admin).post(
            USERS_URL,
            {
                "full_name": "María Peña",
                "email": "maria@t.com",
                "role": "operator",
                "phone": "+57 3001234567",
                "position": "Gerente de Producción",
                "documento_tipo": "CE",
                "documento": "AB12345",
            },
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["user"]["documento_tipo"] == "CE"

    # Checks a field the test client would otherwise fill in.
    @pytest.mark.no_default_costs
    def test_admin_invite_requires_the_complete_profile_and_validates_it(
        self, auth_client, mailoutbox
    ):
        tenant = Tenant.objects.create(name="T", plan="profesional")
        admin = User.objects.create_user(email="a@t.com", password="p", tenant=tenant, role="admin")
        client = auth_client(admin)
        ok = client.post(
            USERS_URL,
            {
                "full_name": "Ana",
                "email": "ana@t.com",
                "role": "operator",
                "phone": "+57 3001234567",
                "position": "Operaria",
                "documento_tipo": "CC",
                "documento": "1032000000",
            },
            format="json",
        )
        assert ok.status_code == 201
        required = client.post(USERS_URL, {"email": "incompleto@t.com"}, format="json")
        assert required.status_code == 400
        assert {"full_name", "role", "phone", "position", "documento_tipo", "documento"} <= set(
            required.data["errors"]
        )
        bad = client.post(
            USERS_URL,
            {"full_name": "Luis", "email": "luis@t.com", "documento_tipo": "CC", "documento": "x1"},
            format="json",
        )
        assert bad.status_code == 400
        bad = client.post(
            USERS_URL, {"full_name": "Luis", "email": "l@t.com", "phone": "123"}, format="json"
        )
        assert bad.status_code == 400

    def test_company_serializer_accepts_accents(self, auth_client):
        tenant = Tenant.objects.create(name="T")
        admin = User.objects.create_user(email="a@t.com", password="p", tenant=tenant, role="admin")
        client = auth_client(admin)
        ok = client.post(
            "/api/v1/auth/companies/",
            {"nombre_legal": "Peñuela & Hijos S.A.S.", "direction": "Cra 45 # 12-30, Medellín"},
            format="json",
        )
        assert ok.status_code == 201, ok.data
        bad = client.post(
            "/api/v1/auth/companies/", {"nombre_legal": "<x>", "direction": "ok"}, format="json"
        )
        assert bad.status_code == 400


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def _google_get(userinfo, people=None, people_exc=None):
    def _get(url, **kwargs):
        if "tokeninfo" in url:
            return _Resp({"aud": OUR_CLIENT, "email": "jose@gmail.com", "email_verified": "true"})
        if "people.googleapis.com" in url:
            if people_exc:
                raise people_exc
            return people
        return _Resp(userinfo)

    return _get


USERINFO = {
    "name": "José Ángel Muñoz",
    "given_name": "José Ángel",
    "family_name": "Muñoz",
    "picture": "https://lh3.googleusercontent.com/a/x",
    "locale": "es-419",
}


@pytest.fixture
def allowed_client(settings):
    settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [OUR_CLIENT]


@pytest.mark.django_db
class TestGoogleProfile:
    def _post(self, getter):
        with patch("accounts.serializers.http_requests.get", getter):
            return APIClient().post(GOOGLE_URL, {"access_token": "tok-secreto"})

    def test_profile_with_people_phone_e164(self, allowed_client):
        people = _Resp(
            {"phoneNumbers": [{"value": "+57 300 123 4567", "canonicalForm": "+573001234567"}]}
        )
        resp = self._post(_google_get(USERINFO, people))
        assert resp.status_code == 200
        assert resp.data["is_new_user"] is True
        assert resp.data["profile"] == {
            "name": "José Ángel Muñoz",
            "given_name": "José Ángel",
            "family_name": "Muñoz",
            "phone": "+57 3001234567",
            "picture": "https://lh3.googleusercontent.com/a/x",
            "locale": "es-419",
            "email": "jose@gmail.com",
        }
        user = User.objects.get(email="jose@gmail.com")
        assert user.full_name == "José Ángel Muñoz"
        assert user.tenant.name == "Mi finca"

    def test_people_sends_bearer_and_short_timeout(self, allowed_client):
        calls = []

        def getter(url, **kwargs):
            calls.append((url, kwargs))
            return _google_get(USERINFO, _Resp({}, 403))(url, **kwargs)

        self._post(getter)
        people = [c for c in calls if "people.googleapis.com" in c[0]][0][1]
        assert people["params"]["personFields"] == "phoneNumbers,names"
        assert people["headers"]["Authorization"] == "Bearer tok-secreto"
        assert people["timeout"] <= 5

    @pytest.mark.parametrize("status", [401, 403, 500])
    def test_people_denied_gives_null_phone(self, allowed_client, status):
        resp = self._post(_google_get(USERINFO, _Resp({}, status)))
        assert resp.status_code == 200
        assert resp.data["profile"]["phone"] is None
        assert "access" in resp.data

    def test_people_timeout_does_not_fail_login(self, allowed_client):
        resp = self._post(_google_get(USERINFO, people_exc=requests.exceptions.Timeout()))
        assert resp.status_code == 200
        assert resp.data["profile"]["phone"] is None

    def test_people_invalid_json_does_not_fail_login(self, allowed_client):
        class Bad(_Resp):
            def json(self):
                raise ValueError("x")

        resp = self._post(_google_get(USERINFO, Bad({})))
        assert resp.status_code == 200
        assert resp.data["profile"]["phone"] is None

    def test_national_phone_assumes_colombia(self, allowed_client):
        people = _Resp({"phoneNumbers": [{"value": "300 123 4567"}]})
        resp = self._post(_google_get(USERINFO, people))
        assert resp.data["profile"]["phone"] == "+57 3001234567"

    def test_no_phone_numbers(self, allowed_client):
        resp = self._post(_google_get(USERINFO, _Resp({"names": []})))
        assert resp.data["profile"]["phone"] is None

    def test_without_userinfo_falls_back_to_email(self, allowed_client):
        getter = _google_get({})
        resp = self._post(getter)
        assert resp.data["profile"]["name"] is None
        assert User.objects.get(email="jose@gmail.com").full_name == "jose"

    def test_existing_user_gets_profile_without_changes(self, allowed_client):
        tenant = Tenant.objects.create(name="Mi Finca Real")
        User.objects.create_user(
            email="jose@gmail.com", password="p", tenant=tenant, full_name="Nombre Propio"
        )
        resp = self._post(_google_get(USERINFO, _Resp({})))
        assert resp.data["is_new_user"] is False
        assert resp.data["profile"]["email"] == "jose@gmail.com"
        assert User.objects.get(email="jose@gmail.com").full_name == "Nombre Propio"
        assert Tenant.objects.get(pk=tenant.pk).name == "Mi Finca Real"

    def test_rejected_token_returns_no_profile(self, allowed_client):
        def getter(url, **kwargs):
            if "tokeninfo" in url:
                return _Resp({"aud": "otra.apps.googleusercontent.com", "email": "a@b.com"})
            raise AssertionError("no debe consultar userinfo ni People con un aud ajeno")

        resp = self._post(getter)
        assert resp.status_code == 400
        assert "profile" not in resp.data

    def test_unverified_email_never_reaches_people(self, allowed_client):
        def getter(url, **kwargs):
            if "tokeninfo" in url:
                return _Resp({"aud": OUR_CLIENT, "email": "a@b.com", "email_verified": "false"})
            raise AssertionError("no debe consultar Google con un email sin verificar")

        assert self._post(getter).status_code == 400

    def test_token_and_phone_not_logged(self, allowed_client, caplog):
        people = _Resp({"phoneNumbers": [{"value": "+57 3001234567"}]}, 403)
        with caplog.at_level("DEBUG"):
            self._post(_google_get(USERINFO, people))
        assert "tok-secreto" not in caplog.text
        assert "3001234567" not in caplog.text


class TestGooglePhoneNormalization:
    def test_split_e164(self):
        assert split_e164("573001234567") == ("57", "3001234567")
        assert split_e164("16505551234") == ("1", "6505551234")
        assert split_e164("34612345678") == ("34", "612345678")
        assert split_e164("351912345678") == ("351", "912345678")
        assert split_e164("12") is None

    def test_other_region_national_is_none(self):
        assert normalize_google_phone({"value": "650 555 1234"}, "en-US") is None

    def test_co_locale(self):
        assert normalize_google_phone({"value": "3001234567"}, "es-CO") == "+57 3001234567"


class TestSession:
    def test_refresh_lifetime_is_180_days_sliding(self):
        jwt = dj_settings.SIMPLE_JWT
        assert jwt["REFRESH_TOKEN_LIFETIME"] == timedelta(days=180)
        assert jwt["ACCESS_TOKEN_LIFETIME"] == timedelta(hours=24)
        assert jwt["ROTATE_REFRESH_TOKENS"] is True
        assert jwt["BLACKLIST_AFTER_ROTATION"] is True

    @pytest.mark.django_db
    def test_refresh_returns_new_refresh_of_180_days(self):
        from rest_framework_simplejwt.tokens import RefreshToken

        tenant = Tenant.objects.create(name="T")
        User.objects.create_user(email="s@t.com", password="pass1234", tenant=tenant)
        login = APIClient().post(
            "/api/v1/auth/login/", {"email": "s@t.com", "password": "pass1234"}
        )
        resp = APIClient().post("/api/v1/auth/refresh/", {"refresh": refresh_of(login)})
        assert resp.status_code == 200
        new = RefreshToken(refresh_of(resp))
        assert new["exp"] - new["iat"] == 180 * 24 * 3600
        assert refresh_of(resp) != refresh_of(login)
