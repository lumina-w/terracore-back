"""`last_login` ("Último acceso") es la última vez que se usó la app, y el admin edita su
propio nombre."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from accounts.services import LAST_LOGIN_THROTTLE, generate_tokens_for_user, touch_last_login
from core.models import Tenant
from tests.auth_helpers import refresh_of

ME = "/api/v1/auth/users/me/"
LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"


@pytest.fixture
def user(db):
    tenant = Tenant.objects.create(name="T", plan="semilla")
    return User.objects.create_user(
        email="a@ult.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN, full_name="Ana"
    )


def _client(user):
    c = APIClient()
    c.credentials(
        HTTP_AUTHORIZATION=f"Bearer {CustomTokenObtainPairSerializer.get_token(user).access_token}"
    )
    return c


def _stale(user, minutes=60):
    User.objects.filter(pk=user.pk).update(last_login=timezone.now() - timedelta(minutes=minutes))


@pytest.mark.django_db
class TestLastLogin:
    def test_password_login_sets_it(self, user):
        assert user.last_login is None
        resp = APIClient().post(
            LOGIN, {"email": "a@ult.com", "password": "pass1234"}, format="json"
        )
        assert resp.status_code == 200
        user.refresh_from_db()
        assert user.last_login is not None

    def test_token_generation_paths_google_and_email_confirmation_set_it(self, user):
        generate_tokens_for_user(user)
        user.refresh_from_db()
        assert user.last_login is not None
        first = user.last_login
        generate_tokens_for_user(user)  # un login siempre escribe, sin tope
        user.refresh_from_db()
        assert user.last_login > first

    def test_refresh_sets_it_with_a_throttle(self, user):
        tokens = generate_tokens_for_user(user)
        _stale(user, 60)
        resp = APIClient().post(REFRESH, {"refresh": tokens["refresh"]}, format="json")
        assert resp.status_code == 200, resp.data
        user.refresh_from_db()
        assert timezone.now() - user.last_login < timedelta(minutes=1)
        # Un segundo refresh dentro del tope no vuelve a escribir.
        stamp = user.last_login
        APIClient().post(REFRESH, {"refresh": refresh_of(resp)}, format="json")
        user.refresh_from_db()
        assert user.last_login == stamp

    def test_invalid_refresh_changes_nothing(self, user):
        _stale(user, 60)
        before = User.objects.get(pk=user.pk).last_login
        resp = APIClient().post(REFRESH, {"refresh": "no-es-un-token"}, format="json")
        assert resp.status_code == 401
        assert User.objects.get(pk=user.pk).last_login == before

    def test_authenticated_activity_updates_it_once_per_window(self, user):
        _stale(user, 60)
        client = _client(user)
        assert client.get(ME).status_code == 200
        stamp = User.objects.get(pk=user.pk).last_login
        assert timezone.now() - stamp < timedelta(minutes=1)
        client.get(ME)
        client.get(ME)
        assert User.objects.get(pk=user.pk).last_login == stamp

    def test_throttle_does_not_write_inside_the_window_and_does_after_it(self, user):
        now = timezone.now()
        User.objects.filter(pk=user.pk).update(last_login=now - timedelta(minutes=5))
        user.refresh_from_db()
        assert touch_last_login(user, now=now) is False
        user.last_login = now - LAST_LOGIN_THROTTLE - timedelta(seconds=1)
        assert touch_last_login(user, now=now) is True
        assert User.objects.get(pk=user.pk).last_login == now

    def test_activity_costs_no_extra_query_inside_the_window(self, user, django_assert_num_queries):
        User.objects.filter(pk=user.pk).update(last_login=timezone.now())
        user.refresh_from_db()
        with django_assert_num_queries(0):
            touch_last_login(user)

    def test_a_failure_never_breaks_the_request(self, user):
        _stale(user, 60)
        with (
            mock.patch("accounts.services.logger"),
            mock.patch.object(User.objects, "filter", side_effect=RuntimeError("db")),
        ):
            assert touch_last_login(user) is False

    def test_field_stays_read_only(self, user):
        _stale(user, 60)
        old = User.objects.get(pk=user.pk).last_login
        resp = _client(user).patch(ME, {"last_login": "2020-01-01T00:00:00Z"}, format="json")
        assert resp.status_code == 200
        assert User.objects.get(pk=user.pk).last_login >= old
        assert resp.data["last_login"] is not None


@pytest.mark.django_db
class TestOwnName:
    def test_admin_changes_own_name(self, user):
        resp = _client(user).patch(ME, {"full_name": "Ana María Pérez"}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["full_name"] == "Ana María Pérez"
        user.refresh_from_db()
        assert user.full_name == "Ana María Pérez"
        assert user.email == "a@ult.com"
        # Los demás lugares leen el nombre vivo del usuario, sin copia.
        admin_list = _client(user).get("/api/v1/auth/users/")
        rows = admin_list.data["results"] if isinstance(admin_list.data, dict) else admin_list.data
        assert any(r["full_name"] == "Ana María Pérez" for r in rows)

    def test_invalid_name_is_rejected(self, user):
        resp = _client(user).patch(ME, {"full_name": "<b>x</b>"}, format="json")
        assert resp.status_code == 400
        assert "full_name" in resp.data["errors"]

    def test_unchanged_name_is_not_revalidated(self, user):
        User.objects.filter(pk=user.pk).update(full_name="Ana 123 vieja")
        resp = _client(User.objects.get(pk=user.pk)).patch(
            ME, {"full_name": "Ana 123 vieja", "position": "Gerente"}, format="json"
        )
        assert resp.status_code == 200

    def test_operator_cannot_change_name_but_can_resend_it(self, user):
        op = User.objects.create_user(
            email="op@ult.com",
            password="pass1234",
            tenant=user.tenant,
            role=User.Role.OPERATOR,
            full_name="Beto",
        )
        c = _client(op)
        resp = c.patch(ME, {"full_name": "Otro Nombre"}, format="json")
        assert resp.status_code == 403
        assert "administrador" in resp.data["detail"]
        assert User.objects.get(pk=op.pk).full_name == "Beto"
        assert c.patch(ME, {"full_name": "Beto"}, format="json").status_code == 200


@pytest.mark.django_db
class TestAdminOnlyProfileFields:
    def _operator(self, user):
        return User.objects.create_user(
            email="op2@ult.com",
            password="pass1234",
            tenant=user.tenant,
            role=User.Role.OPERATOR,
            full_name="Beto",
            phone="+57 3001234567",
            position="Operario",
        )

    def test_operator_cannot_change_phone_or_position(self, user):
        op = self._operator(user)
        c = _client(op)
        for body in ({"phone": "+57 3109998888"}, {"position": "Jefe"}):
            resp = c.patch(ME, body, format="json")
            assert resp.status_code == 403, body
            assert "administrador" in resp.data["detail"]
        op.refresh_from_db()
        assert (op.phone, op.position) == ("+57 3001234567", "Operario")

    def test_operator_resending_same_values_is_fine(self, user):
        op = self._operator(user)
        body = {"full_name": "Beto", "phone": "+57 3001234567", "position": "Operario"}
        assert _client(op).patch(ME, body, format="json").status_code == 200

    def test_admin_changes_phone_and_position(self, user):
        resp = _client(user).patch(
            ME, {"phone": "+57 3001234567", "position": "Gerente"}, format="json"
        )
        assert resp.status_code == 200, resp.data
        user.refresh_from_db()
        assert (user.phone, user.position) == ("+57 3001234567", "Gerente")


@pytest.mark.django_db
class TestOwnEmail:
    def test_user_changes_own_email_normalized(self, user):
        resp = _client(user).patch(ME, {"email": "Nuevo@Ult.com"}, format="json")
        assert resp.status_code == 200, resp.data
        user.refresh_from_db()
        assert user.email == "nuevo@ult.com"

    def test_any_role_can_change_own_email(self, user):
        op = User.objects.create_user(
            email="op3@ult.com", password="pass1234", tenant=user.tenant, role=User.Role.OPERATOR
        )
        resp = _client(op).patch(ME, {"email": "op3b@ult.com"}, format="json")
        assert resp.status_code == 200, resp.data

    def test_email_of_another_account_is_rejected_case_insensitive(self, user):
        User.objects.create_user(email="otro@ult.com", password="pass1234", tenant=user.tenant)
        resp = _client(user).patch(ME, {"email": "OTRO@ult.com"}, format="json")
        assert resp.status_code == 400
        assert "email" in resp.data["errors"]
        user.refresh_from_db()
        assert user.email == "a@ult.com"

    def test_resending_own_email_is_fine(self, user):
        resp = _client(user).patch(ME, {"email": "a@ult.com"}, format="json")
        assert resp.status_code == 200, resp.data
