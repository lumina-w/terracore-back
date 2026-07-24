import json

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Tenant

REGISTER_URL = "/api/v1/auth/register/"

SECRET_COMPANY = "Hacienda La Esperanza"


def _payload(**overrides):
    payload = {
        "email": "nuevo@t.com",
        "password": "Str0ng!passw0rd",
        "full_name": "Nuevo Usuario",
        "farm_name": "Finca Nueva",
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
class TestRegisterDoesNotLeakOtherTenants:
    def test_duplicate_documento_does_not_reveal_company_name(self):
        tenant = Tenant.objects.create(name=SECRET_COMPANY)
        User.objects.create_user(
            email="dueno@otra.com",
            password="Str0ng!passw0rd",
            tenant=tenant,
            documento="1020304050",
        )

        resp = APIClient().post(REGISTER_URL, _payload(documento="1020304050"))

        assert resp.status_code == 400
        body = json.dumps(resp.data, default=str)
        assert SECRET_COMPANY not in body
        assert "empresa" not in body

    def test_duplicate_documento_does_not_echo_the_document(self):
        tenant = Tenant.objects.create(name=SECRET_COMPANY)
        User.objects.create_user(
            email="dueno@otra.com",
            password="Str0ng!passw0rd",
            tenant=tenant,
            documento="1020304050",
        )

        resp = APIClient().post(REGISTER_URL, _payload(documento="1020304050"))

        assert resp.status_code == 400
        assert "1020304050" not in json.dumps(resp.data, default=str)

    def test_duplicate_documento_still_blocks_registration(self):
        tenant = Tenant.objects.create(name=SECRET_COMPANY)
        User.objects.create_user(
            email="dueno@otra.com",
            password="Str0ng!passw0rd",
            tenant=tenant,
            documento="1020304050",
        )

        resp = APIClient().post(REGISTER_URL, _payload(documento="1020304050"))

        assert resp.status_code == 400
        assert not User.objects.filter(email="nuevo@t.com").exists()

    def test_duplicate_nit_does_not_echo_the_nit(self):
        Tenant.objects.create(name=SECRET_COMPANY, nit="900123456-7")

        resp = APIClient().post(REGISTER_URL, _payload(nit="900123456-7"))

        assert resp.status_code == 400
        body = json.dumps(resp.data, default=str)
        assert "900123456-7" not in body
        assert SECRET_COMPANY not in body
