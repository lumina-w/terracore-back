"""Role permissions verified on /api/v1/animals/ (representative endpoint)."""
import pytest
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from rest_framework.test import APIClient

ANIMALS_URL = '/api/v1/animals/'


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f'Bearer {str(token.access_token)}')
    return c


def _animal_payload(code='X1'):
    return {'code': code, 'name': 'Test Animal', 'type': 'bovino'}


@pytest.mark.django_db
class TestReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(ANIMALS_URL).status_code == 200

    def test_post_403(self, users):
        _, _, ro = users
        assert _client(ro).post(ANIMALS_URL, _animal_payload()).status_code == 403

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        animal = Animal.objects.create(tenant=ta, code='RD1', name='Del', type='bovino')
        assert _client(ro).delete(f'{ANIMALS_URL}{animal.pk}/').status_code == 403


@pytest.mark.django_db
class TestOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(ANIMALS_URL).status_code == 200

    def test_post_201(self, users):
        _, op, _ = users
        assert _client(op).post(ANIMALS_URL, _animal_payload('OP1')).status_code == 201

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        animal = Animal.objects.create(tenant=ta, code='OD1', name='Del', type='bovino')
        assert _client(op).delete(f'{ANIMALS_URL}{animal.pk}/').status_code == 403


@pytest.mark.django_db
class TestAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(ANIMALS_URL).status_code == 200

    def test_post_201(self, users):
        adm, _, _ = users
        assert _client(adm).post(ANIMALS_URL, _animal_payload('ADM1')).status_code == 201

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        animal = Animal.objects.create(tenant=ta, code='AD1', name='Del', type='bovino')
        assert _client(adm).delete(f'{ANIMALS_URL}{animal.pk}/').status_code == 204
