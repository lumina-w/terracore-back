"""Cambiar o restablecer la contraseña cierra las sesiones abiertas.

Antes solo se llamaba a `set_password`: quien tuviera una sesión (un access de
24 h y un refresh de 180 días que se renueva solo) la conservaba aunque el dueño
cambiara o recuperara la contraseña.

- Restablecer con el enlace del correo cierra TODAS las sesiones del usuario.
- Cambiarla con sesión iniciada cierra las DEMÁS: la respuesta trae un par nuevo
  para el dispositivo que hizo el cambio.

El corte es `User.session_version`, que cada token lleva en un claim
(`accounts.services.session_is_current`), no una fecha contra `iat`.
"""

import secrets
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import PasswordResetToken, User
from accounts.serializers import CustomTokenObtainPairSerializer
from accounts.services import SESSION_VERSION_CLAIM, generate_tokens_for_user
from core.models import Tenant
from notifications.authentication import JWTAuthenticationWithUser
from tests.auth_helpers import refresh_of, tokens_of

LOGIN_URL = "/api/v1/auth/login/"
REFRESH_URL = "/api/v1/auth/refresh/"
RESET_URL = "/api/v1/auth/reset-password/"
CHANGE_URL = "/api/v1/auth/users/me/change-password/"
ME_URL = "/api/v1/auth/users/me/"
SYNC_URL = "/api/v1/sync/"


def _pw(*parts):
    """Arma una contraseña de prueba por partes: un literal completo junto a una
    clave `password` parece una credencial real para gitleaks."""
    return "-".join(parts)


OLD_PW = _pw("Actual", "2026x")
NEW_PW = _pw("Nueva", "Clave", "2026")
OTHER_PW = _pw("Otra", "Clave", "2026")


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="Finca Sesiones")


@pytest.fixture
def user(tenant):
    return User.objects.create_user(
        email="dueno@finca.com", password=OLD_PW, tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def teammate(tenant):
    return User.objects.create_user(
        email="operario@finca.com", password=OLD_PW, tenant=tenant, role=User.Role.OPERATOR
    )


def _login(email, password=OLD_PW):
    """Una sesión como la abre un dispositivo: el par que entrega el login."""
    resp = APIClient().post(LOGIN_URL, {"email": email, "password": password}, format="json")
    assert resp.status_code == 200, resp.data
    return tokens_of(resp)


def _api(access):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    return client


def _refresh(refresh):
    return APIClient().post(REFRESH_URL, {"refresh": refresh}, format="json")


def _reset_token(user):
    token = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=user, token=token)
    return token


def _reset(user, password=NEW_PW):
    resp = APIClient().post(
        RESET_URL, {"token": _reset_token(user), "new_password": password}, format="json"
    )
    assert resp.status_code == 200, resp.data
    return resp


def _change(access, *, current=OLD_PW, new=NEW_PW):
    body = {"new_password": new}
    if current is not None:
        body["current_password"] = current
    return _api(access).post(CHANGE_URL, body, format="json")


def _assert_session_open(pair):
    assert _api(pair["access"]).get(ME_URL).status_code == 200
    assert _api(pair["access"]).get(SYNC_URL).status_code == 200


def _assert_session_closed(pair):
    """Access rechazado por REST y por `/sync/` (leer y empujar) y refresh
    rechazado, siempre con el 401 que el cliente ya trata como sesión terminada."""
    for resp in (
        _api(pair["access"]).get(ME_URL),
        _api(pair["access"]).get(SYNC_URL),
        _api(pair["access"]).post(SYNC_URL, {}, format="json"),
        _refresh(pair["refresh"]),
    ):
        assert resp.status_code == 401, resp.content
        body = resp.json()
        assert body["code"] == "token_not_valid"
        assert isinstance(body["detail"], str) and body["detail"]


# ── Restablecer con el enlace del correo ─────────────────────────────────────


def test_reset_closes_every_session_of_the_user(user):
    phone = _login(user.email)
    laptop = _login(user.email)
    _assert_session_open(phone)

    _reset(user)

    _assert_session_closed(phone)
    _assert_session_closed(laptop)


def test_after_a_reset_the_new_password_opens_a_working_session(user):
    _login(user.email)
    _reset(user)

    old = APIClient().post(LOGIN_URL, {"email": user.email, "password": OLD_PW}, format="json")
    fresh = _login(user.email, NEW_PW)

    assert old.status_code == 400
    _assert_session_open(fresh)
    assert _refresh(fresh["refresh"]).status_code == 200


def test_reset_does_not_touch_other_users_of_the_tenant(user, teammate):
    theirs = _login(teammate.email)

    _reset(user)

    _assert_session_open(theirs)
    assert _refresh(theirs["refresh"]).status_code == 200


def test_a_reset_link_closes_nothing_until_it_is_used(user, teammate):
    """El admin envía el enlace (`UserResetPasswordView`): mientras nadie lo use,
    la sesión del usuario sigue abierta. Usarlo sí la cierra."""
    session = _login(teammate.email)
    with patch("accounts.services.send_mail"):
        sent = _api(_login(user.email)["access"]).post(
            f"/api/v1/auth/users/{teammate.pk}/reset-password/"
        )
    assert sent.status_code == 200
    _assert_session_open(session)
    assert _refresh(session["refresh"]).status_code == 200

    link = PasswordResetToken.objects.filter(user=teammate).latest("created_at")
    used = APIClient().post(RESET_URL, {"token": link.token, "new_password": NEW_PW}, format="json")

    assert used.status_code == 200
    _assert_session_closed(session)


def test_a_rejected_reset_closes_nothing(user):
    session = _login(user.email)

    weak = APIClient().post(
        RESET_URL, {"token": _reset_token(user), "new_password": "corta"}, format="json"
    )
    bad_link = APIClient().post(
        RESET_URL, {"token": "no-existe", "new_password": NEW_PW}, format="json"
    )

    assert weak.status_code == 400
    assert bad_link.status_code == 400
    _assert_session_open(session)


# ── Cambiarla con sesión iniciada ────────────────────────────────────────────


def test_change_keeps_this_device_and_closes_the_others(user):
    phone = _login(user.email)
    laptop = _login(user.email)

    resp = _change(laptop["access"])

    assert resp.status_code == 200
    assert resp.data["detail"] == "Contraseña actualizada correctamente."
    fresh = {"access": resp.data["access"], "refresh": refresh_of(resp)}
    # El dispositivo que hizo el cambio sigue dentro con el par de la respuesta...
    _assert_session_open(fresh)
    assert _api(fresh["access"]).post(SYNC_URL, {}, format="json").status_code == 200
    # ...y los demás quedan fuera, igual que el par con el que se pidió el cambio.
    _assert_session_closed(phone)
    _assert_session_closed(laptop)


def test_the_returned_pair_keeps_refreshing(user):
    """La sesión deslizante sigue igual para el dispositivo que cambió la clave:
    su refresh rota y el par rotado también sirve."""
    resp = _change(_login(user.email)["access"])

    rotated = _refresh(refresh_of(resp))

    assert rotated.status_code == 200
    _assert_session_open(rotated.data)
    assert _refresh(refresh_of(rotated)).status_code == 200


def test_change_does_not_touch_other_users_of_the_tenant(user, teammate):
    theirs = _login(teammate.email)

    assert _change(_login(user.email)["access"]).status_code == 200

    _assert_session_open(theirs)
    assert _refresh(theirs["refresh"]).status_code == 200


@pytest.mark.parametrize(
    ("current", "new"),
    [(OTHER_PW, NEW_PW), (OLD_PW, "Corta1!")],
    ids=["clave-actual-incorrecta", "clave-nueva-debil"],
)
def test_a_rejected_change_closes_nothing_and_returns_no_tokens(user, current, new):
    phone = _login(user.email)
    laptop = _login(user.email)

    resp = _change(laptop["access"], current=current, new=new)

    assert resp.status_code == 400
    assert "access" not in resp.data and "refresh" not in resp.data
    _assert_session_open(phone)
    _assert_session_open(laptop)


def test_forced_change_of_a_temporary_password_keeps_working(user):
    """El flujo de `/cambiar-clave`: entra con la temporal, la cambia y sigue."""
    user.must_change_password = True
    user.save(update_fields=["must_change_password"])
    login = _login(user.email)
    assert login["must_change_password"] is True

    resp = _change(login["access"])

    assert resp.status_code == 200
    me = _api(resp.data["access"]).get(ME_URL)
    assert me.status_code == 200
    assert me.data["must_change_password"] is False
    assert _login(user.email, NEW_PW)["must_change_password"] is False


# ── Primera contraseña: cuenta de Google y usuario invitado ──────────────────


def test_google_account_sets_its_first_password_and_stays_signed_in(tenant):
    """Sin contraseña usable no se pide la actual. La sesión de Google que hizo
    el cambio sigue con el par nuevo; cualquier otra se cierra."""
    account = User.objects.create_user(email="google@finca.com", tenant=tenant)
    account.set_unusable_password()
    account.save()
    this_device = generate_tokens_for_user(account)
    other_device = generate_tokens_for_user(account)

    resp = _change(this_device["access"], current=None)

    assert resp.status_code == 200
    account.refresh_from_db()
    assert account.check_password(NEW_PW)
    _assert_session_open(resp.data)
    _assert_session_closed(other_device)
    _assert_session_open(_login(account.email, NEW_PW))


def test_invited_user_creates_the_password_with_the_link_and_signs_in(tenant):
    """Así queda un usuario recién invitado (`UserListCreateView.post`)."""
    invited = User.objects.create_user(
        email="invitado@finca.com", password=None, tenant=tenant, role=User.Role.OPERATOR
    )
    invited.must_change_password = True
    invited.save(update_fields=["must_change_password"])

    _reset(invited)

    session = _login(invited.email, NEW_PW)
    assert session["must_change_password"] is False
    _assert_session_open(session)
    assert _refresh(session["refresh"]).status_code == 200


# ── El corte: contador en el token, no una fecha contra `iat` ────────────────


def test_tokens_minted_in_the_same_second_are_told_apart(user):
    """`iat` va en segundos enteros. Con el reloj detenido, el par anterior al
    cambio y el nuevo llevan el mismo `iat`: aun así el primero deja de servir y
    el segundo sirve, porque lo que se compara es `session_version`."""
    frozen = datetime.now(UTC).replace(microsecond=0)
    with patch("rest_framework_simplejwt.tokens.aware_utcnow", return_value=frozen):
        before = _login(user.email)
        resp = _change(before["access"])
        after = tokens_of(resp)

        assert AccessToken(before["access"])["iat"] == AccessToken(after["access"])["iat"]
        assert RefreshToken(before["refresh"])["iat"] == RefreshToken(after["refresh"])["iat"]
        _assert_session_closed(before)
        _assert_session_open(after)


def test_every_issued_token_carries_the_session_version(user):
    login = _login(user.email)
    rotated = tokens_of(_refresh(login["refresh"]))
    changed = tokens_of(_change(rotated["access"]))

    for pair, expected in ((login, 0), (rotated, 0), (changed, 1)):
        assert AccessToken(pair["access"])[SESSION_VERSION_CLAIM] == expected
        assert RefreshToken(pair["refresh"], verify=False)[SESSION_VERSION_CLAIM] == expected
    user.refresh_from_db()
    assert user.session_version == 1


def test_a_session_older_than_the_claim_works_until_the_first_change(user):
    """Los tokens emitidos antes de este cambio no traen el claim: siguen
    sirviendo (nadie queda fuera con el despliegue) y se cierran, como los demás,
    con el primer cambio de contraseña."""
    refresh = CustomTokenObtainPairSerializer.get_token(user)
    del refresh[SESSION_VERSION_CLAIM]
    legacy = {"access": str(refresh.access_token), "refresh": str(refresh)}
    assert SESSION_VERSION_CLAIM not in AccessToken(legacy["access"])

    _assert_session_open(legacy)
    rotated = _refresh(legacy["refresh"])
    assert rotated.status_code == 200
    assert SESSION_VERSION_CLAIM not in AccessToken(rotated.data["access"])

    _reset(user)

    _assert_session_closed(tokens_of(rotated))


def test_the_session_check_costs_no_extra_query(user, django_assert_num_queries):
    """La autenticación ya carga al usuario: la sesión se compara con ese objeto."""
    token = AccessToken(_login(user.email)["access"])

    with django_assert_num_queries(1):
        assert JWTAuthenticationWithUser().get_user(token) == user


# ── La respuesta de una sesión cerrada ───────────────────────────────────────


def test_refresh_of_a_closed_session_is_401_never_500(user):
    session = _login(user.email)
    _reset(user)
    client = APIClient(raise_request_exception=False)

    for _ in range(2):
        resp = client.post(REFRESH_URL, {"refresh": session["refresh"]}, format="json")

        assert resp.status_code == 401
        assert resp.json() == {
            "detail": "La sesión fue cerrada. Inicia sesión de nuevo.",
            "code": "token_not_valid",
        }


def test_refresh_of_a_deleted_user_is_401_never_500(user, teammate):
    """simplejwt busca al usuario del refresh con `get()`: si ya no existía, la
    excepción llegaba como 500 y el cliente, que solo cierra la sesión con un
    400/401, se quedaba reintentando."""
    session = _login(teammate.email)
    teammate.delete()

    resp = APIClient(raise_request_exception=False).post(
        REFRESH_URL, {"refresh": session["refresh"]}, format="json"
    )

    assert resp.status_code == 401
    assert resp.json()["code"] == "token_not_valid"


def test_closed_session_gets_401_even_when_the_tenant_would_answer_403(user, tenant):
    """Una cuenta inactiva o de solo lectura responde 403 a casi todo. Un token de
    una sesión cerrada no llega a eso: es 401, para que el cliente pida el login."""
    session = _login(user.email)
    _reset(user)

    tenant.billing_status = "past_due"
    tenant.save(update_fields=["billing_status"])
    read_only_write = _api(session["access"]).post(SYNC_URL, {}, format="json")

    tenant.active = False
    tenant.save(update_fields=["active"])
    inactive = _api(session["access"]).get("/api/v1/animals/")

    assert read_only_write.status_code == 401
    assert inactive.status_code == 401
    assert inactive.json()["code"] == "token_not_valid"
