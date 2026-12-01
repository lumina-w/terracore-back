import pytest
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Tenant
from tests.auth_helpers import REFRESH_COOKIE, refresh_of

LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"
LOGOUT = "/api/v1/auth/logout/"
HEADER = {"HTTP_X_TERRACORE_AUTH": "1"}


@pytest.fixture
def user(db):
    tenant = Tenant.objects.create(name="Cookie")
    return User.objects.create_user(email="cookie@example.com", password="pass1234", tenant=tenant)


def _login(client, user):
    resp = client.post(LOGIN, {"email": user.email, "password": "pass1234"}, format="json")
    assert resp.status_code == 200, resp.data
    return resp


def test_login_sets_an_httponly_strict_cookie_scoped_to_auth(user):
    resp = _login(APIClient(), user)
    cookie = resp.cookies[REFRESH_COOKIE]
    assert "refresh" not in resp.data
    assert resp.data["access"]
    assert cookie["httponly"]
    assert cookie["secure"]
    assert cookie["samesite"] == "Strict"
    assert cookie["path"] == "/api/v1/auth/"
    assert int(cookie["max-age"]) == 180 * 24 * 3600


def test_refresh_with_the_cookie_rotates_it(user):
    client = APIClient()
    first = refresh_of(_login(client, user))
    resp = client.post(REFRESH, {}, format="json", **HEADER)
    assert resp.status_code == 200, resp.data
    assert resp.data["access"]
    assert "refresh" not in resp.data
    assert refresh_of(resp) != first


def test_cookie_refresh_without_the_custom_header_is_refused(user):
    client = APIClient()
    _login(client, user)
    resp = client.post(REFRESH, {}, format="json")
    assert resp.status_code == 403


def test_refresh_without_any_token_is_401_and_clears_the_cookie(db):
    resp = APIClient().post(REFRESH, {}, format="json", **HEADER)
    assert resp.status_code == 401
    assert resp.cookies[REFRESH_COOKIE].value == ""


def test_a_token_in_the_body_still_moves_to_the_cookie(user):
    """A device signed in before the cookie keeps its session once."""
    refresh = refresh_of(_login(APIClient(), user))
    resp = APIClient().post(REFRESH, {"refresh": refresh}, format="json")
    assert resp.status_code == 200
    assert refresh_of(resp)
    assert "refresh" not in resp.data


def test_logout_with_the_cookie_blacklists_and_clears_it(user):
    client = APIClient()
    refresh = refresh_of(_login(client, user))
    resp = client.post(LOGOUT, {}, format="json", **HEADER)
    assert resp.status_code == 205
    assert resp.cookies[REFRESH_COOKIE].value == ""
    reuse = APIClient().post(REFRESH, {"refresh": refresh}, format="json")
    assert reuse.status_code == 401


def test_cookie_logout_without_the_header_is_refused(user):
    client = APIClient()
    _login(client, user)
    assert client.post(LOGOUT, {}, format="json").status_code == 403


def test_cors_allows_the_custom_header():
    from django.conf import settings

    assert "x-terracore-auth" in settings.CORS_ALLOW_HEADERS
