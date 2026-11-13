"""Queda constancia de que cada cuenta aceptó los Términos, la Política de privacidad
y la Política de Habeas Data.

Antes la casilla del registro solo se comprobaba en el navegador: `register/` no
recibía nada, crear una cuenta con Google no preguntaba y `User` no guardaba nada.

- `register/` exige `accept_terms: true` y la cuenta nace con la constancia.
- `google/` exige lo mismo cuando el correo no tiene cuenta: sin ella responde
  `terms_required` y no crea nada. Entrar a una cuenta que ya existe no cambia.
- A quien no tiene constancia (cuentas anteriores, usuarios invitados) `users/me/`
  le dice `terms_acceptance_required` y `users/me/accept-terms/` la registra. El
  resto de la API no se bloquea: quien frena es el cliente.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.constants import LEGAL_DOCUMENT_VERSIONS, TERMS_ACCEPTANCE_DOCUMENTS
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from accounts.services import record_terms_acceptance
from console.access import OPS_CONSOLE_GROUP
from core.models import Tenant

# Estos tests tratan de la propia regla: sin el `accept_terms` por defecto de conftest.
pytestmark = [pytest.mark.django_db, pytest.mark.no_default_terms]

REGISTER_URL = "/api/v1/auth/register/"
LOGIN_URL = "/api/v1/auth/login/"
GOOGLE_URL = "/api/v1/auth/google/"
ME_URL = "/api/v1/auth/users/me/"
ACCEPT_URL = "/api/v1/auth/users/me/accept-terms/"
USERS_URL = "/api/v1/auth/users/"
RESET_URL = "/api/v1/auth/reset-password/"
OUR_CLIENT = "terracore.apps.googleusercontent.com"

TERMS_MSG = "Debes aceptar los Términos, la Política de privacidad y la Política de Habeas Data."
CURRENT = {"terminos": "2026-07-18", "privacidad": "2026-09-24", "habeas_data": "2026-05-06"}


def _pw(*parts):
    """Contraseña de prueba por partes: un literal completo junto a una clave
    `password` parece una credencial real para gitleaks."""
    return "-".join(parts)


PW = _pw("Clave", "Segura", "2026")


def _signup(**extra):
    return {
        "email": "nueva@finca.com",
        "password": PW,
        "full_name": "Ana Ruiz",
        "farm_name": "Finca Nueva",
        **extra,
    }


def _register(**extra):
    with patch("accounts.serializers.send_confirmation_email"):
        return APIClient().post(REGISTER_URL, _signup(**extra), format="json")


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _recent(moment):
    return moment is not None and timezone.now() - moment < timedelta(minutes=1)


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Antigua")


@pytest.fixture
def old_account(tenant):
    """Una cuenta de antes de este cambio: nunca aceptó nada."""
    return User.objects.create_user(
        email="antigua@finca.com", password=PW, tenant=tenant, role=User.Role.ADMIN
    )


# ── Versiones: un solo lugar ─────────────────────────────────────────────────


def test_the_versions_live_in_one_place_with_the_dates_of_the_public_pages():
    assert LEGAL_DOCUMENT_VERSIONS == {
        "terminos": "2026-07-18",
        "privacidad": "2026-09-24",
        "habeas_data": "2026-05-06",
    }
    # La casilla nombra los tres documentos, y de los tres queda la versión.
    assert TERMS_ACCEPTANCE_DOCUMENTS == ("terminos", "privacidad", "habeas_data")


# ── Registro con correo ──────────────────────────────────────────────────────


def test_register_with_the_acceptance_stores_when_and_which_versions():
    resp = _register(accept_terms=True)

    assert resp.status_code == 201
    user = User.objects.get(email="nueva@finca.com")
    assert _recent(user.terms_accepted_at)
    assert user.terms_versions == CURRENT


@pytest.mark.parametrize(
    "extra",
    [{}, {"accept_terms": False}, {"accept_terms": None}, {"accept_terms": "quizás"}],
    ids=["ausente", "false", "null", "otra-cosa"],
)
def test_register_without_the_acceptance_is_a_field_error_and_creates_nothing(extra):
    resp = _register(**extra)

    assert resp.status_code == 400
    body = resp.json()
    assert body["errors"]["accept_terms"] == [TERMS_MSG]
    assert isinstance(body["detail"], str) and body["detail"]
    assert not User.objects.filter(email="nueva@finca.com").exists()
    assert not Tenant.objects.filter(name="Finca Nueva").exists()


def test_the_stored_versions_are_the_ones_in_force_when_accepting(monkeypatch):
    monkeypatch.setitem(LEGAL_DOCUMENT_VERSIONS, "terminos", "2027-01-15")

    assert _register(accept_terms=True).status_code == 201

    user = User.objects.get(email="nueva@finca.com")
    assert user.terms_versions == {**CURRENT, "terminos": "2027-01-15"}


# ── Google ───────────────────────────────────────────────────────────────────


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


@pytest.fixture
def google(settings):
    """Google responde por `ana@gmail.com`; `google.valid = False` es un token que
    venció (tokeninfo deja de reconocerlo)."""
    settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [OUR_CLIENT]

    class _Google:
        valid = True

        def get(self, url, **kwargs):
            if "tokeninfo" in url:
                if not self.valid:
                    return _Resp({"error": "invalid_token"}, status_code=400)
                return _Resp(
                    {"aud": OUR_CLIENT, "email": "ana@gmail.com", "email_verified": "true"}
                )
            return _Resp({"name": "Ana Ruiz"})

    fake = _Google()
    with patch("accounts.serializers.http_requests.get", fake.get):
        yield fake


def _google(**extra):
    return APIClient().post(GOOGLE_URL, {"access_token": "token-de-google", **extra}, format="json")


@pytest.mark.parametrize("extra", [{}, {"accept_terms": False}], ids=["ausente", "false"])
def test_google_does_not_create_an_account_without_the_acceptance(google, extra):
    tenants = Tenant.objects.count()

    resp = _google(**extra)

    assert resp.status_code == 400
    assert resp.json() == {"detail": TERMS_MSG, "code": "terms_required"}
    assert not User.objects.filter(email="ana@gmail.com").exists()
    assert Tenant.objects.count() == tenants


def test_google_creates_the_account_with_the_acceptance_and_stores_it(google):
    resp = _google(accept_terms=True)

    assert resp.status_code == 200
    assert resp.data["is_new_user"] is True
    assert resp.data["terms_acceptance_required"] is False
    user = User.objects.get(email="ana@gmail.com")
    assert _recent(user.terms_accepted_at)
    assert user.terms_versions == CURRENT


def test_the_same_google_token_serves_the_second_request(google):
    """El cliente repite la petición con el mismo token de Google y la casilla."""
    first = _google()
    second = _google(accept_terms=True)

    assert first.json()["code"] == "terms_required"
    assert second.status_code == 200
    assert User.objects.filter(email="ana@gmail.com").count() == 1


def test_a_google_token_that_expired_in_between_creates_nothing(google):
    assert _google().json()["code"] == "terms_required"
    google.valid = False

    resp = _google(accept_terms=True)

    assert resp.status_code == 400
    assert "code" not in resp.json()
    assert "Token de Google inválido." in str(resp.json())
    assert not User.objects.filter(email="ana@gmail.com").exists()


def test_google_login_to_an_existing_account_is_not_affected(google, tenant):
    existing = User.objects.create_user(email="ana@gmail.com", tenant=tenant)

    resp = _google()

    assert resp.status_code == 200
    assert resp.data["is_new_user"] is False
    assert "access" in resp.data
    # Entra, y es la pantalla de aceptación del cliente la que la pide después.
    assert resp.data["terms_acceptance_required"] is True
    existing.refresh_from_db()
    assert existing.terms_accepted_at is None


def test_google_with_an_invalid_acceptance_value_is_a_field_error(google):
    resp = _google(accept_terms="quizás")

    assert resp.status_code == 400
    assert resp.json()["errors"]["accept_terms"] == [TERMS_MSG]
    assert not User.objects.filter(email="ana@gmail.com").exists()


# ── A quién le falta: `users/me/` y el login ─────────────────────────────────


def test_me_says_the_acceptance_is_missing_for_an_account_from_before(old_account):
    resp = _api(old_account).get(ME_URL)

    assert resp.status_code == 200
    assert resp.data["terms_acceptance_required"] is True


def test_me_does_not_ask_an_account_that_registered_with_the_acceptance():
    _register(accept_terms=True)
    user = User.objects.get(email="nueva@finca.com")
    user.is_active = True
    user.save(update_fields=["is_active"])

    assert _api(user).get(ME_URL).data["terms_acceptance_required"] is False
    login = APIClient().post(LOGIN_URL, {"email": user.email, "password": PW}, format="json")
    assert login.data["terms_acceptance_required"] is False


def test_login_also_says_it(old_account):
    resp = APIClient().post(LOGIN_URL, {"email": old_account.email, "password": PW}, format="json")

    assert resp.status_code == 200
    assert resp.data["terms_acceptance_required"] is True


def test_an_invited_user_has_to_accept_on_first_entry(old_account):
    """La invita un admin, crea su contraseña con el enlace y, al entrar, le falta aceptar."""
    with patch("accounts.services.send_mail"):
        invited = _api(old_account).post(
            USERS_URL,
            {"email": "operario@finca.com", "full_name": "Luis Mora", "role": "operator"},
            format="json",
        )
    assert invited.status_code == 201, invited.data
    user = User.objects.get(email="operario@finca.com")
    link = user.password_reset_tokens.get()
    reset = APIClient().post(RESET_URL, {"token": link.token, "new_password": PW}, format="json")
    assert reset.status_code == 200

    login = APIClient().post(LOGIN_URL, {"email": user.email, "password": PW}, format="json")

    assert login.data["terms_acceptance_required"] is True
    session = APIClient()
    session.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
    assert session.get(ME_URL).data["terms_acceptance_required"] is True


def test_the_flag_cannot_be_turned_off_through_the_profile(old_account):
    resp = _api(old_account).patch(ME_URL, {"terms_acceptance_required": False}, format="json")

    assert resp.status_code == 200
    assert resp.data["terms_acceptance_required"] is True
    old_account.refresh_from_db()
    assert old_account.terms_accepted_at is None


def test_the_rest_of_the_api_is_not_blocked_while_the_acceptance_is_missing(old_account):
    """El freno es del cliente, como `must_change_password`."""
    client = _api(old_account)

    assert client.get("/api/v1/animals/").status_code == 200
    assert client.get("/api/v1/sync/").status_code == 200
    assert client.get("/api/v1/billing/status/").status_code == 200


# ── Registrar la aceptación ──────────────────────────────────────────────────


def test_accepting_stores_it_and_turns_the_flag_off(old_account):
    resp = _api(old_account).post(ACCEPT_URL, {"accept_terms": True}, format="json")

    assert resp.status_code == 200
    assert resp.data["terms_acceptance_required"] is False
    old_account.refresh_from_db()
    assert _recent(old_account.terms_accepted_at)
    assert old_account.terms_versions == CURRENT
    assert _api(old_account).get(ME_URL).data["terms_acceptance_required"] is False


def test_accepting_twice_keeps_the_first_record(old_account, monkeypatch):
    client = _api(old_account)
    assert client.post(ACCEPT_URL, {"accept_terms": True}, format="json").status_code == 200
    old_account.refresh_from_db()
    first = old_account.terms_accepted_at

    # El texto cambia después: la segunda aceptación no pisa la primera.
    monkeypatch.setitem(LEGAL_DOCUMENT_VERSIONS, "terminos", "2027-01-15")
    again = client.post(ACCEPT_URL, {"accept_terms": True}, format="json")

    assert again.status_code == 200
    assert again.data["terms_acceptance_required"] is False
    old_account.refresh_from_db()
    assert old_account.terms_accepted_at == first
    assert old_account.terms_versions == CURRENT


def test_a_new_version_does_not_ask_again(old_account, monkeypatch):
    """La regla solo mira si hay una aceptación, no de qué versión."""
    record_terms_acceptance(old_account)
    monkeypatch.setitem(LEGAL_DOCUMENT_VERSIONS, "privacidad", "2027-03-01")

    assert _api(old_account).get(ME_URL).data["terms_acceptance_required"] is False


@pytest.mark.parametrize(
    "body",
    [{}, {"accept_terms": False}, {"accept_terms": None}, {"accept_terms": "quizás"}],
    ids=["ausente", "false", "null", "otra-cosa"],
)
def test_accepting_without_the_acceptance_is_a_field_error(old_account, body):
    resp = _api(old_account).post(ACCEPT_URL, body, format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["accept_terms"] == [TERMS_MSG]
    old_account.refresh_from_db()
    assert old_account.terms_accepted_at is None


def test_accepting_needs_a_session():
    assert APIClient().post(ACCEPT_URL, {"accept_terms": True}, format="json").status_code == 401


def test_accepting_touches_only_the_user_who_accepts(old_account, tenant):
    other = User.objects.create_user(email="otro@finca.com", password=PW, tenant=tenant)

    _api(old_account).post(ACCEPT_URL, {"accept_terms": True}, format="json")

    other.refresh_from_db()
    assert other.terms_accepted_at is None
    assert _api(other).get(ME_URL).data["terms_acceptance_required"] is True


def test_a_read_only_or_inactive_account_can_still_accept(old_account, tenant):
    """Una cuenta morosa responde 403 a las escrituras y una inactiva a casi todo:
    aceptar los Términos es de la persona y pasa igual, o nadie saldría de esa pantalla."""
    tenant.billing_status = "past_due"
    tenant.save(update_fields=["billing_status"])
    client = _api(old_account)
    assert client.post("/api/v1/sync/", {}, format="json").status_code == 403

    read_only = client.post(ACCEPT_URL, {"accept_terms": True}, format="json")

    tenant.active = False
    tenant.save(update_fields=["active"])
    inactive = client.post(ACCEPT_URL, {"accept_terms": True}, format="json")

    assert read_only.status_code == 200
    assert inactive.status_code == 200
    old_account.refresh_from_db()
    assert old_account.terms_accepted_at is not None


# ── Personal interno ─────────────────────────────────────────────────────────


def test_console_staff_is_not_part_of_this(tenant):
    """Ni el panel ni el admin de Django miran la aceptación, y a un `is_staff`
    con tenant la API tampoco se la pide."""
    root = User.objects.create_user(
        email="root@terracore.co", password=PW, is_staff=True, is_superuser=True
    )
    ops = User.objects.create_user(email="ops@terracore.co", password=PW)
    ops.groups.add(Group.objects.get_or_create(name=OPS_CONSOLE_GROUP)[0])
    staff_with_tenant = User.objects.create_user(
        email="soporte@terracore.co", password=PW, tenant=tenant, is_staff=True
    )
    assert root.terms_accepted_at is None and ops.terms_accepted_at is None

    for user in (root, ops):
        session = Client()
        session.force_login(user)
        assert session.get(reverse("console:tenant-list")).status_code == 200
    admin_session = Client()
    admin_session.force_login(root)
    assert admin_session.get(reverse("admin:index")).status_code == 200

    assert _api(staff_with_tenant).get(ME_URL).data["terms_acceptance_required"] is False
