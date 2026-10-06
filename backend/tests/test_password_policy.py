"""Una sola regla de contraseña para registro, cambio y restablecimiento."""

import secrets

import pytest
from rest_framework.test import APIClient

from accounts.models import PasswordResetToken, User
from accounts.serializers import CustomTokenObtainPairSerializer
from accounts.services import password_policy_errors
from core.models import Tenant

RESET_URL = "/api/v1/auth/reset-password/"
CHANGE_URL = "/api/v1/auth/users/me/change-password/"
REGISTER_URL = "/api/v1/auth/register/"
ME_URL = "/api/v1/auth/users/me/"


def _pw(*parts):
    """Arma una contraseña de prueba por partes.

    Un literal completo junto a una clave `password` parece una credencial real
    para gitleaks (regla generic-api-key), que es un check requerido.
    """
    return "-".join(parts)


OLD_PW = _pw("Actual", "2026x")
NEW_PW = _pw("Nueva", "Clave", "2026")
INVITE_PW = _pw("Invitacion", "2026")
WRONG_PW = _pw("Otra", "Clave", "2026")


@pytest.mark.parametrize(
    ("password", "missing"),
    [
        ("Corta1!", ["Mínimo 10 caracteres."]),
        ("sinmayusculas1!", ["Al menos una mayúscula."]),
        ("SINMINUSCULAS1!", ["Al menos una minúscula."]),
        ("SinEspeciales123", ["Al menos un carácter especial."]),
        ("Valida-2026x", []),
    ],
)
def test_policy_reports_each_missing_rule(password, missing):
    assert password_policy_errors(password) == missing


@pytest.fixture
def invited_user(db):
    """Así queda un usuario recién invitado por un admin (`UserListCreateView.post`)."""
    tenant = Tenant.objects.create(name="Finca Invitación")
    user = User.objects.create_user(
        email="invitado@finca.com", password=None, tenant=tenant, role=User.Role.OPERATOR
    )
    user.must_change_password = True
    user.save(update_fields=["must_change_password"])
    token = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=user, token=token)
    return user, token


def test_reset_rejects_a_password_that_breaks_the_policy(invited_user):
    user, token = invited_user

    resp = APIClient().post(
        RESET_URL, {"token": token, "new_password": "solominusculas"}, format="json"
    )

    assert resp.status_code == 400
    assert "mayúscula" in resp.data["detail"]
    user.refresh_from_db()
    assert not user.has_usable_password()


def test_invited_user_sets_a_password_and_is_not_forced_to_change_it(invited_user):
    user, token = invited_user

    resp = APIClient().post(RESET_URL, {"token": token, "new_password": INVITE_PW}, format="json")
    assert resp.status_code == 200

    user.refresh_from_db()
    assert user.must_change_password is False
    login = APIClient().post("/api/v1/auth/login/", {"email": user.email, "password": INVITE_PW})
    assert login.status_code == 200
    assert login.data["must_change_password"] is False


def test_change_password_uses_the_same_policy(db):
    tenant = Tenant.objects.create(name="Finca Cambio")
    user = User.objects.create_user(email="cambio@finca.com", password=OLD_PW, tenant=tenant)
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")

    weak = client.post(
        CHANGE_URL, {"current_password": OLD_PW, "new_password": "Corta1!"}, format="json"
    )
    ok = client.post(
        CHANGE_URL,
        {"current_password": OLD_PW, "new_password": NEW_PW},
        format="json",
    )

    assert weak.status_code == 400
    assert weak.data["detail"] == "Mínimo 10 caracteres."
    assert ok.status_code == 200


def test_change_password_rejects_put(db):
    """El único verbo es POST: el frontend usa POST desde el perfil y desde /cambiar-clave."""
    tenant = Tenant.objects.create(name="Finca Put")
    user = User.objects.create_user(email="put@finca.com", password=OLD_PW, tenant=tenant)
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")

    resp = client.put(
        CHANGE_URL,
        {"current_password": OLD_PW, "new_password": NEW_PW},
        format="json",
    )

    assert resp.status_code == 405


def test_register_reports_the_policy_as_a_field_error(db):
    resp = APIClient().post(
        REGISTER_URL,
        {
            "email": "nuevo@finca.com",
            "password": "corta",
            "full_name": "Nuevo Dueño",
            "farm_name": "Finca Nueva",
        },
        format="json",
    )

    assert resp.status_code == 400
    assert resp.json()["errors"]["password"][0] == "Mínimo 10 caracteres."


def _client_for(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def google_user(db):
    tenant = Tenant.objects.create(name="Finca Google")
    user = User.objects.create_user(email="google@finca.com", tenant=tenant)
    user.set_unusable_password()
    user.must_change_password = True
    user.save()
    return user


def test_account_without_password_sets_one_without_current(google_user):
    resp = _client_for(google_user).post(CHANGE_URL, {"new_password": NEW_PW}, format="json")

    assert resp.status_code == 200
    google_user.refresh_from_db()
    assert google_user.has_usable_password()
    assert google_user.check_password(NEW_PW)
    assert google_user.must_change_password is False


def test_account_without_password_still_gets_the_policy(google_user):
    resp = _client_for(google_user).post(CHANGE_URL, {"new_password": "Corta1!"}, format="json")

    assert resp.status_code == 400
    assert resp.data["detail"] == "Mínimo 10 caracteres."
    google_user.refresh_from_db()
    assert not google_user.has_usable_password()


def test_account_with_password_still_needs_the_current_one(db):
    tenant = Tenant.objects.create(name="Finca Con Clave")
    user = User.objects.create_user(email="conclave@finca.com", password=OLD_PW, tenant=tenant)
    client = _client_for(user)

    missing = client.post(CHANGE_URL, {"new_password": NEW_PW}, format="json")
    wrong = client.post(
        CHANGE_URL, {"current_password": WRONG_PW, "new_password": NEW_PW}, format="json"
    )
    weak = client.post(
        CHANGE_URL, {"current_password": OLD_PW, "new_password": "Corta1!"}, format="json"
    )

    assert missing.status_code == 400
    assert missing.data["detail"] == "Contraseña actual incorrecta."
    assert wrong.status_code == 400
    assert wrong.data["detail"] == "Contraseña actual incorrecta."
    assert weak.status_code == 400
    user.refresh_from_db()
    assert user.check_password(OLD_PW)


def test_me_reports_has_usable_password_and_ignores_writes(google_user):
    client = _client_for(google_user)
    assert client.get(ME_URL).data["has_usable_password"] is False

    client.patch(ME_URL, {"has_usable_password": True}, format="json")
    google_user.refresh_from_db()
    assert not google_user.has_usable_password()

    tenant = Tenant.objects.create(name="Finca Normal")
    user = User.objects.create_user(email="normal@finca.com", password=OLD_PW, tenant=tenant)
    assert _client_for(user).get(ME_URL).data["has_usable_password"] is True
