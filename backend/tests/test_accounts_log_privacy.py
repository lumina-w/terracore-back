"""Los errores al enviar correos de cuenta se registran sin el email del usuario.

`logger.exception` escribía la dirección en el mensaje (confirmación, reenvío,
recuperación de contraseña, invitación). Ahora usa el id del usuario, o nada
donde el servicio solo recibe el email, y el traceback se conserva.
"""

import logging
import smtplib
from unittest.mock import patch

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from accounts import services
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

pytestmark = pytest.mark.django_db

EMAIL = "privado.logs@example.com"
FAILURES = [smtplib.SMTPException("fallo simulado"), RuntimeError("fallo simulado")]


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _user(email=EMAIL, **fields):
    tenant = Tenant.objects.create(name="Finca Logs")
    return User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=User.Role.ADMIN, **fields
    )


def _send_fails(error):
    return patch.object(services, "send_mail", side_effect=error)


def _assert_logged_without_email(caplog, logger_name, email=EMAIL):
    records = [r for r in caplog.records if r.name == logger_name]
    # Sigue siendo `logger.exception`: nivel error y con el traceback.
    assert records, f"sin registros de {logger_name}"
    assert all(r.levelno == logging.ERROR and r.exc_info for r in records)
    assert email not in caplog.text
    assert all(email not in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("error", FAILURES, ids=["smtp", "unexpected"])
class TestServicesLogWithoutEmail:
    def test_confirmation_email(self, caplog, error):
        with caplog.at_level(logging.ERROR, logger="accounts.services"), _send_fails(error):
            with pytest.raises(type(error)):
                services.send_confirmation_email(EMAIL, "123456")

        _assert_logged_without_email(caplog, "accounts.services")

    def test_password_reset_email(self, caplog, error):
        user = _user()

        with caplog.at_level(logging.ERROR, logger="accounts.services"), _send_fails(error):
            with pytest.raises(type(error)):
                services.send_password_reset_email(user, "tok")

        _assert_logged_without_email(caplog, "accounts.services")
        assert str(user.pk) in caplog.text


class TestViewsLogWithoutEmail:
    def test_forgot_password(self, caplog):
        user = _user(is_active=True)

        with caplog.at_level(logging.ERROR), _send_fails(FAILURES[0]):
            resp = APIClient().post(
                "/api/v1/auth/forgot-password/", {"email": EMAIL}, format="json"
            )

        assert resp.status_code == 200
        _assert_logged_without_email(caplog, "accounts.views")
        assert str(user.pk) in caplog.text

    def test_resend_confirmation(self, caplog):
        user = _user(is_active=False)

        with caplog.at_level(logging.ERROR), _send_fails(FAILURES[0]):
            resp = APIClient().post(
                "/api/v1/auth/resend-confirmation/", {"email": EMAIL}, format="json"
            )

        assert resp.status_code == 200
        _assert_logged_without_email(caplog, "accounts.views")
        assert str(user.pk) in caplog.text

    def test_user_invitation(self, caplog):
        admin = _user(email="admin.logs@example.com", is_active=True)
        token = CustomTokenObtainPairSerializer.get_token(admin)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")

        with caplog.at_level(logging.ERROR), _send_fails(FAILURES[0]):
            resp = client.post(
                "/api/v1/auth/users/",
                {"full_name": "Invitada", "email": EMAIL, "role": "operator"},
                format="json",
            )

        assert resp.status_code == 400
        assert resp.data["invitation_sent"] is False
        _assert_logged_without_email(caplog, "accounts.views")
        # El alta se deshizo: ya no hay usuario, así que tampoco su id en el log.
        assert not User.objects.filter(email=EMAIL).exists()
