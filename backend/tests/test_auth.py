import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Tenant
from tests.auth_helpers import refresh_of

LOGIN_URL = "/api/v1/auth/login/"
REFRESH_URL = "/api/v1/auth/refresh/"
LOGOUT_URL = "/api/v1/auth/logout/"
LOGIN_LOCATION_URL = "/api/v1/auth/login-locations/"


@pytest.mark.django_db
class TestLogin:
    def test_valid_credentials_returns_tokens(self):
        tenant = Tenant.objects.create(name="T1")
        User.objects.create_user(email="valid@t.com", password="pass1234", tenant=tenant)
        resp = APIClient().post(LOGIN_URL, {"email": "valid@t.com", "password": "pass1234"})
        assert resp.status_code == 200
        assert "access" in resp.data
        # The refresh token travels only as an HttpOnly cookie.
        assert "refresh" not in resp.data
        cookie = resp.cookies["tc_refresh"]
        assert cookie.value and cookie["httponly"] and cookie["samesite"] == "Strict"

    def test_invalid_credentials_returns_400_generic(self):
        resp = APIClient().post(LOGIN_URL, {"email": "ghost@x.com", "password": "wrong"})
        assert resp.status_code == 400
        assert "access" not in resp.data
        assert "refresh" not in resp.data

    def test_tenantless_user_returns_400_generic(self):
        User.objects.create_user(email="notenant@x.com", password="pass1234", tenant=None)
        resp = APIClient().post(LOGIN_URL, {"email": "notenant@x.com", "password": "pass1234"})
        assert resp.status_code == 400
        # must not leak tenant-specific info — generic message only
        assert "access" not in resp.data
        assert "refresh" not in resp.data


@pytest.mark.django_db
class TestRefresh:
    def test_valid_refresh_returns_200(self):
        tenant = Tenant.objects.create(name="T2")
        User.objects.create_user(email="refresh@t.com", password="pass1234", tenant=tenant)
        login = APIClient().post(LOGIN_URL, {"email": "refresh@t.com", "password": "pass1234"})
        resp = APIClient().post(REFRESH_URL, {"refresh": refresh_of(login)})
        assert resp.status_code == 200


@pytest.mark.django_db
class TestLogout:
    def _login(self, email="logout@t.com"):
        tenant = Tenant.objects.create(name="TLogout")
        user = User.objects.create_user(email=email, password="pass1234", tenant=tenant)
        login = APIClient().post(LOGIN_URL, {"email": email, "password": "pass1234"})
        return user, refresh_of(login)

    def test_valid_refresh_returns_205(self, auth_client):
        user, refresh_token = self._login("logout1@t.com")
        resp = auth_client(user).post(LOGOUT_URL, {"refresh": refresh_token})
        assert resp.status_code == 205

    def test_blacklisted_token_returns_400(self, auth_client):
        user, refresh_token = self._login("logout2@t.com")
        client = auth_client(user)
        client.post(LOGOUT_URL, {"refresh": refresh_token})
        resp = client.post(LOGOUT_URL, {"refresh": refresh_token})
        assert resp.status_code == 400

    def test_refresh_is_rejected_after_logout(self, auth_client):
        user, refresh_token = self._login("logout3@t.com")
        assert auth_client(user).post(LOGOUT_URL, {"refresh": refresh_token}).status_code == 205

        resp = APIClient().post(REFRESH_URL, {"refresh": refresh_token})

        assert resp.status_code == 401


@pytest.mark.django_db
class TestLoginLocation:
    def _login(self, email):
        tenant = Tenant.objects.create(name=f"Tenant {email}")
        user = User.objects.create_user(email=email, password="pass1234", tenant=tenant)
        login = APIClient().post(LOGIN_URL, {"email": email, "password": "pass1234"})
        return user, refresh_of(login)

    def test_saves_authorized_rounded_location(self, users, auth_client):
        user, *_ = users
        response = auth_client(user).post(
            LOGIN_LOCATION_URL,
            {"latitude": "6.25", "longitude": "-75.57", "accuracy_meters": 850},
        )

        assert response.status_code == 201
        location = user.login_locations.get()
        assert str(location.latitude) == "6.25"
        assert str(location.longitude) == "-75.57"
        assert location.accuracy_meters == 850
        assert location.tenant_id == user.tenant_id

    def test_rejects_out_of_range_coordinates(self, users, auth_client):
        user, *_ = users
        response = auth_client(user).post(
            LOGIN_LOCATION_URL,
            {"latitude": "91.00", "longitude": "-75.57"},
        )

        assert response.status_code == 400

    def test_requires_a_session(self):
        response = APIClient().post(LOGIN_LOCATION_URL, {"latitude": "6.25", "longitude": "-75.57"})

        assert response.status_code == 401

    def test_logout_works_with_an_expired_access_token(self):
        """El cliente cierra sesión cuando el access ya venció: el refresh es la
        credencial y tiene que quedar en blacklist igual."""
        user, refresh_token = self._login("logout4@t.com")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer vencido.o.basura")

        resp = client.post(LOGOUT_URL, {"refresh": refresh_token})

        assert resp.status_code == 205
        assert APIClient().post(REFRESH_URL, {"refresh": refresh_token}).status_code == 401

    def test_logout_without_access_token_blacklists_the_refresh(self):
        user, refresh_token = self._login("logout5@t.com")

        resp = APIClient().post(LOGOUT_URL, {"refresh": refresh_token})

        assert resp.status_code == 205
        assert APIClient().post(REFRESH_URL, {"refresh": refresh_token}).status_code == 401

    @pytest.mark.parametrize(
        "body",
        [{}, {"refresh": ""}, {"refresh": 123}, {"refresh": ["a"]}, ["no", "objeto"]],
    )
    def test_missing_or_malformed_refresh_is_400(self, body):
        resp = APIClient().post(LOGOUT_URL, body, format="json")

        assert resp.status_code == 400
        assert resp.json()["detail"] == "Refresh token requerido."

    def test_invalid_refresh_is_400(self):
        resp = APIClient().post(LOGOUT_URL, {"refresh": "no.es.un-token"}, format="json")

        assert resp.status_code == 400
        assert resp.json()["detail"] == "Token inválido o expirado."

    def test_access_token_in_place_of_refresh_is_400(self):
        user, _ = self._login("logout6@t.com")
        access = APIClient().post(LOGIN_URL, {"email": "logout6@t.com", "password": "pass1234"})

        resp = APIClient().post(LOGOUT_URL, {"refresh": access.data["access"]}, format="json")

        assert resp.status_code == 400


# ── Resend Confirmation ────────────────────────────────────────────────────────

RESEND_URL = "/api/v1/auth/resend-confirmation/"


@pytest.fixture(autouse=False)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
class TestResendConfirmation:
    def _unconfirmed_user(self, email="unconfirmed@t.com"):
        tenant = Tenant.objects.create(name="TResend")
        return User.objects.create_user(
            email=email, password="pass1234", tenant=tenant, is_active=False
        )

    def test_resend_confirmation_email_sent(self, clear_cache, mailoutbox):
        user = self._unconfirmed_user()
        resp = APIClient().post(RESEND_URL, {"email": user.email}, format="json")
        assert resp.status_code == 200
        assert len(mailoutbox) == 1
        assert user.email in mailoutbox[0].to

    def test_resend_confirmation_rate_limit(self, clear_cache):
        user = self._unconfirmed_user("ratelimit@t.com")
        client = APIClient()
        for _ in range(3):
            client.post(RESEND_URL, {"email": user.email}, format="json")
        resp = client.post(RESEND_URL, {"email": user.email}, format="json")
        assert resp.status_code == 429

    def test_resend_confirmation_does_not_reveal_account_state(self, clear_cache, mailoutbox):
        """Cuenta ya confirmada, cuenta inexistente y cuenta pendiente deben
        responder igual: si no, este endpoint público dice qué correos tienen
        cuenta en TerraCore."""
        tenant = Tenant.objects.create(name="TConfirmed")
        confirmed = User.objects.create_user(
            email="confirmed@t.com", password="pass1234", tenant=tenant, is_active=True
        )

        already = APIClient().post(RESEND_URL, {"email": confirmed.email}, format="json")
        unknown = APIClient().post(RESEND_URL, {"email": "ghost@nowhere.com"}, format="json")

        assert already.status_code == unknown.status_code == 200
        assert already.data == unknown.data
        assert mailoutbox == []


# ── Register Validations ───────────────────────────────────────────────────────

REGISTER_URL = "/api/v1/auth/register/"

_REGISTER_BASE = {
    "email": "new@test.com",
    "password": "ValidPass1!",
    "full_name": "Test User",
    "farm_name": "Finca Test",
    "accept_terms": True,
}


@pytest.mark.django_db
class TestDocumentoUnique:
    def _existing_user_with_doc(self, doc="12345678"):
        tenant = Tenant.objects.create(name="Empresa Existente")
        return User.objects.create_user(
            email="existing@t.com",
            password="pass1234",
            tenant=tenant,
            documento=doc,
        )

    def test_duplicate_documento_rejected(self, mailoutbox):
        self._existing_user_with_doc("99887766")
        payload = {**_REGISTER_BASE, "documento_tipo": "CC", "documento": "99887766"}
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 400
        assert "documento" in resp.data.get("errors", {})
        error_messages = resp.data["errors"]["documento"]
        assert any("documento" in msg.lower() for msg in error_messages)

    def test_unique_documento_accepted(self, mailoutbox):
        self._existing_user_with_doc("11111111")
        payload = {
            **_REGISTER_BASE,
            "email": "new2@test.com",
            "documento_tipo": "CC",
            "documento": "22222222",
        }
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 201, resp.data

    def test_empty_documento_skips_validation(self, mailoutbox):
        self._existing_user_with_doc("33333333")
        payload = {**_REGISTER_BASE, "email": "new3@test.com", "documento": ""}
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 201


@pytest.mark.django_db
class TestNitUnique:
    def _tenant_with_nit(self, nit="900123456"):
        return Tenant.objects.create(name="Empresa NIT", nit=nit)

    def test_duplicate_nit_rejected(self):
        self._tenant_with_nit("900123456")
        payload = {**_REGISTER_BASE, "nit": "900123456"}
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 400
        assert "nit" in resp.data.get("errors", {})
        error_messages = resp.data["errors"]["nit"]
        assert any("NIT" in msg for msg in error_messages)

    def test_unique_nit_accepted(self, mailoutbox):
        self._tenant_with_nit("900000001")
        payload = {**_REGISTER_BASE, "email": "nit2@test.com", "nit": "900000002-1"}
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 201, resp.data

    def test_empty_nit_accepted(self, mailoutbox):
        payload = {**_REGISTER_BASE, "email": "nonit@test.com", "nit": ""}
        resp = APIClient().post(REGISTER_URL, payload, format="json")
        assert resp.status_code == 201


@pytest.mark.django_db
class TestMeIncludesPosition:
    def test_position_in_me_response(self, auth_client):
        tenant = Tenant.objects.create(name="T-Position")
        user = User.objects.create_user(
            email="position@t.com",
            password="pass1234",
            tenant=tenant,
            position="Gerente de Operaciones",
        )
        resp = auth_client(user).get("/api/v1/auth/users/me/")
        assert resp.status_code == 200
        assert resp.data["position"] == "Gerente de Operaciones"
