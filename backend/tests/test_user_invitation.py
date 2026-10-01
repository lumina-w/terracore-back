"""Invitar a un usuario: correo de acceso y estado real del envío."""

from datetime import timedelta
from unittest import mock

import pytest
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import PasswordResetToken, User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

USERS_URL = "/api/v1/auth/users/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def admin(db):
    tenant = Tenant.objects.create(name="Finca Invita", plan="profesional")
    return User.objects.create_user(
        email="admin@invita.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        full_name="Ana",
    )


BODY = {"full_name": "Nuevo Usuario", "email": "nuevo@invita.com", "role": "operator"}


@pytest.mark.django_db
class TestInvitation:
    def test_sends_the_invitation_and_says_so(self, admin, settings):
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        resp = _client(admin).post(USERS_URL, BODY, format="json")
        assert resp.status_code == 201
        assert resp.data["invitation_sent"] is True
        assert resp.data["email"] == "nuevo@invita.com"
        assert len(mail.outbox) == 1
        sent = mail.outbox[0]
        assert sent.to == ["nuevo@invita.com"]
        assert "invit" in sent.subject.lower()
        assert "/reset-password?token=" in sent.body

    def test_invitation_link_lasts_days_not_an_hour(self, admin, settings):
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        _client(admin).post(USERS_URL, BODY, format="json")
        token = PasswordResetToken.objects.get(user__email="nuevo@invita.com")
        assert token.is_valid()
        token.expires_at = timezone.now() - timedelta(minutes=1)
        assert not token.is_valid()

    def test_plain_reset_token_still_expires_in_an_hour(self, admin):
        token = PasswordResetToken.objects.create(user=admin, token="abc")
        PasswordResetToken.objects.filter(pk=token.pk).update(
            created_at=timezone.now() - timedelta(hours=2)
        )
        token.refresh_from_db()
        assert not token.is_valid()

    def test_failed_send_is_reported_clearly(self, admin):
        with mock.patch("accounts.services.send_mail", side_effect=OSError("smtp down")):
            resp = _client(admin).post(USERS_URL, BODY, format="json")
        assert resp.status_code == 201
        assert resp.data["invitation_sent"] is False
        assert "no pudimos enviar" in resp.data["detail"].lower()
        assert User.objects.filter(email="nuevo@invita.com").exists()

    def test_resend_reports_failure_instead_of_a_500(self, admin):
        user = User.objects.create_user(
            email="x@invita.com", password="pass1234", tenant=admin.tenant, role=User.Role.OPERATOR
        )
        with mock.patch("accounts.services.send_mail", side_effect=OSError("smtp down")):
            resp = _client(admin).post(f"{USERS_URL}{user.pk}/reset-password/", format="json")
        assert resp.status_code == 502
        assert resp.data["invitation_sent"] is False

    def test_resend_ok(self, admin, settings):
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        user = User.objects.create_user(
            email="y@invita.com", password="pass1234", tenant=admin.tenant, role=User.Role.OPERATOR
        )
        resp = _client(admin).post(f"{USERS_URL}{user.pk}/reset-password/", format="json")
        assert resp.status_code == 200
        assert resp.data["invitation_sent"] is True
