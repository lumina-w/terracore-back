from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Tenant

GOOGLE_URL = "/api/v1/auth/google/"
OUR_CLIENT = "terracore.apps.googleusercontent.com"
OTHER_CLIENT = "someoneelse.apps.googleusercontent.com"


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


@pytest.fixture
def allowed_client(settings):
    settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [OUR_CLIENT]


@pytest.fixture
def no_allowed_client(settings):
    settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = []


def _responses(tokeninfo, userinfo=None):
    """Encadena las dos llamadas del serializer: tokeninfo, luego userinfo."""
    userinfo = userinfo if userinfo is not None else {"name": "Ana Ruiz"}

    def _get(url, **kwargs):
        if "tokeninfo" in url:
            return tokeninfo
        return _Resp(userinfo)

    return _get


@pytest.mark.django_db
class TestGoogleAudienceValidation:
    def test_token_from_our_client_is_accepted(self, allowed_client):
        tokeninfo = _Resp({"aud": OUR_CLIENT, "email": "ana@gmail.com", "email_verified": "true"})
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 200
        assert "access" in resp.data

    def test_token_from_another_app_is_rejected(self, allowed_client):
        tokeninfo = _Resp({"aud": OTHER_CLIENT, "email": "ana@gmail.com", "email_verified": "true"})
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "stolen"})
        assert resp.status_code == 400
        assert "access" not in resp.data
        assert not User.objects.filter(email="ana@gmail.com").exists()


@pytest.mark.django_db
class TestGoogleEmailVerified:
    def test_unverified_email_is_rejected(self, allowed_client):
        tokeninfo = _Resp({"aud": OUR_CLIENT, "email": "ana@corp.com", "email_verified": "false"})
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 400

    def test_unverified_email_cannot_take_over_existing_account(self, allowed_client):
        tenant = Tenant.objects.create(name="Finca Ana")
        victim = User.objects.create_user(
            email="ana@corp.com", password="Str0ng!passw0rd", tenant=tenant
        )
        tokeninfo = _Resp({"aud": OUR_CLIENT, "email": "ana@corp.com", "email_verified": False})
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 400
        assert "access" not in resp.data
        victim.refresh_from_db()
        assert victim.email == "ana@corp.com"


@pytest.mark.django_db
class TestGoogleFailsClosedWhenUnconfigured:
    def test_no_configured_client_id_rejects_login(self, no_allowed_client):
        tokeninfo = _Resp({"aud": OUR_CLIENT, "email": "ana@gmail.com", "email_verified": "true"})
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 400
        assert not User.objects.filter(email="ana@gmail.com").exists()


@pytest.mark.django_db
class TestGoogleInvalidToken:
    def test_tokeninfo_non_200_is_rejected(self, allowed_client):
        tokeninfo = _Resp({"error": "invalid_token"}, status_code=400)
        with patch("accounts.serializers.http_requests.get", _responses(tokeninfo)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "garbage"})
        assert resp.status_code == 400


@pytest.mark.django_db
class TestGoogleInvalidJSON:
    def test_tokeninfo_invalid_json_returns_400(self, allowed_client):
        class BadResp:
            status_code = 200

            def json(self):
                raise ValueError("Invalid JSON")

        def _bad_get(url, **kwargs):
            return BadResp()

        with patch("accounts.serializers.http_requests.get", _bad_get):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "token"})
        assert resp.status_code == 400
        assert "access" not in resp.data
        assert "errors" in resp.data
        assert "access_token" in resp.data["errors"]

    def test_userinfo_invalid_json_returns_200(self, allowed_client):
        class BadUserinfoResp:
            status_code = 200

            def json(self):
                raise ValueError("Invalid JSON")

        tokeninfo = _Resp({"aud": OUR_CLIENT, "email": "ana@gmail.com", "email_verified": "true"})

        def _get_with_bad_userinfo(url, **kwargs):
            if "tokeninfo" in url:
                return tokeninfo
            return BadUserinfoResp()

        with patch("accounts.serializers.http_requests.get", _get_with_bad_userinfo):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 200
        assert "access" in resp.data
