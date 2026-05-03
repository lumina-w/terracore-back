import pytest
from rest_framework.test import APIClient

DASHBOARD_URL = '/api/v1/dashboard/'
EXPECTED_KEYS = {
    'animals_active',
    'animals_this_month',
    'supplies_low_stock',
    'vaccines_expired',
    'vaccines_due_soon',
    'production_this_month',
    'production_last_month',
}


@pytest.mark.django_db
class TestDashboard:
    def test_authenticated_returns_200_with_expected_keys(self, auth_client, users):
        adm, _, _ = users
        resp = auth_client(adm).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert EXPECTED_KEYS.issubset(resp.data.keys())

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(DASHBOARD_URL).status_code == 401
