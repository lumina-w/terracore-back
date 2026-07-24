import pytest
from rest_framework.test import APIClient

FORGOT_URL = "/api/v1/auth/forgot-password/"
CONFIRM_URL = "/api/v1/auth/confirm-email/"
REGISTER_URL = "/api/v1/auth/register/"


def _hammer(url, payload, times):
    """Devuelve los status de `times` llamadas seguidas desde la misma IP."""
    client = APIClient()
    return [client.post(url, payload, format="json").status_code for _ in range(times)]


@pytest.mark.django_db
class TestPasswordResetThrottle:
    def test_sixth_request_in_an_hour_is_throttled(self):
        statuses = _hammer(FORGOT_URL, {"email": "quien@sea.com"}, 6)
        assert statuses[:5] == [200] * 5
        assert statuses[5] == 429


@pytest.mark.django_db
class TestEmailConfirmThrottle:
    def test_brute_force_is_cut_off(self):
        statuses = _hammer(
            CONFIRM_URL, {"email": "victima@t.com", "code": "000000"}, 21
        )
        assert 429 in statuses
        # El límite del scope es 20/hora: el intento 21 ya no pasa.
        assert statuses[20] == 429


@pytest.mark.django_db
class TestRegisterThrottle:
    def test_mass_registration_is_cut_off(self):
        payload = {
            "email": "a@t.com",
            "password": "Str0ng!passw0rd",
            "full_name": "A",
            "farm_name": "F",
        }
        statuses = _hammer(REGISTER_URL, payload, 11)
        assert statuses[10] == 429


@pytest.mark.django_db
class TestThrottleDoesNotTouchBusinessEndpoints:
    def test_authenticated_listing_is_not_throttled(self, users):
        from accounts.serializers import CustomTokenObtainPairSerializer

        admin, _, _ = users
        token = CustomTokenObtainPairSerializer.get_token(admin)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
        statuses = [client.get("/api/v1/animals/").status_code for _ in range(30)]
        assert 429 not in statuses
