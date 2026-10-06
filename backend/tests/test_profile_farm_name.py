"""`farm_name` del perfil: el nombre escrito al registrarse, vacío con Google."""

from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from accounts.constants import GOOGLE_PROVISIONAL_TENANT_NAME
from accounts.models import User
from core.models import Tenant
from tests.test_profile_identity import (
    BASE,
    GOOGLE_URL,
    ME_URL,
    OUR_CLIENT,
    REGISTER_URL,
    USERINFO,
    _google_get,
)


@pytest.mark.django_db
class TestFarmNameInProfile:
    def test_manual_signup_shows_the_name_typed_at_registration(self, auth_client):
        resp = APIClient().post(
            REGISTER_URL, {**BASE, "farm_name": "Finca La Esperanza"}, format="json"
        )
        assert resp.status_code == 201
        user = User.objects.get(email=BASE["email"])
        User.objects.filter(pk=user.pk).update(is_active=True)  # sin confirmar el correo
        user.refresh_from_db()
        me = auth_client(user).get(ME_URL)
        assert me.status_code == 200
        assert me.data["farm_name"] == "Finca La Esperanza"
        assert me.data["tenant_name"] == "Finca La Esperanza"

    def test_google_signup_shows_it_empty(self, auth_client, settings):
        settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [OUR_CLIENT]
        with patch("accounts.serializers.http_requests.get", _google_get(USERINFO)):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "tok"})
        assert resp.status_code == 200
        user = User.objects.get(email="jose@gmail.com")
        assert user.tenant.name == GOOGLE_PROVISIONAL_TENANT_NAME
        me = auth_client(user).get(ME_URL)
        assert me.data["farm_name"] == ""
        assert me.data["farm_name"] != user.full_name

    def test_saving_with_empty_farm_name_keeps_the_tenant_name(self, auth_client):
        tenant = Tenant.objects.create(name=GOOGLE_PROVISIONAL_TENANT_NAME)
        user = User.objects.create_user(
            email="g@t.com", password="p", tenant=tenant, role=User.Role.ADMIN
        )
        client = auth_client(user)
        resp = client.patch(ME_URL, {"full_name": "Nombre Nuevo", "farm_name": ""}, format="json")
        assert resp.status_code == 200
        assert resp.data["farm_name"] == ""
        tenant.refresh_from_db()
        assert tenant.name == GOOGLE_PROVISIONAL_TENANT_NAME

    def test_onboarding_replaces_the_placeholder(self, auth_client):
        tenant = Tenant.objects.create(name=GOOGLE_PROVISIONAL_TENANT_NAME)
        user = User.objects.create_user(
            email="g@t.com", password="p", tenant=tenant, role=User.Role.ADMIN
        )
        resp = auth_client(user).patch(ME_URL, {"farm_name": "Hacienda Real"}, format="json")
        assert resp.status_code == 200
        assert resp.data["farm_name"] == "Hacienda Real"
