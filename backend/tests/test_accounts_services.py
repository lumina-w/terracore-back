"""Tests unitarios de accounts/services.py (email, tokens, blacklist)."""

from unittest.mock import patch

import pytest
from rest_framework_simplejwt.tokens import RefreshToken

from accounts import services
from accounts.models import User
from core.models import Tenant

pytestmark = pytest.mark.django_db


def _user(**kwargs):
    tenant = Tenant.objects.create(name="SvcFarm")
    defaults = dict(
        email="svc@farm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


class TestGenerateTokens:
    def test_embeds_tenant_and_role_claims(self):
        user = _user()
        tokens = services.generate_tokens_for_user(user)

        assert "access" in tokens and "refresh" in tokens
        refresh = RefreshToken(tokens["refresh"])
        assert refresh["tenant_id"] == str(user.tenant_id)
        assert refresh["role"] == user.role


class TestBlacklist:
    def test_blacklists_a_valid_refresh_token(self):
        from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

        user = _user()
        refresh = RefreshToken.for_user(user)
        jti = refresh["jti"]

        services.blacklist_refresh_token(str(refresh))

        assert BlacklistedToken.objects.filter(token__jti=jti).exists()

    def test_invalid_token_raises(self):
        with pytest.raises(Exception):
            services.blacklist_refresh_token("not-a-token")


class TestPasswordResetEmail:
    def test_sends_email_with_reset_link(self, settings):
        settings.FRONTEND_URL = "https://app.example.com"
        user = _user(full_name="Álvaro Núñez")

        with patch.object(services, "send_mail") as send:
            services.send_password_reset_email(user, "tok123")

        send.assert_called_once()
        kwargs = send.call_args.kwargs
        assert kwargs["recipient_list"] == [user.email]
        # El nombre se normaliza a ASCII para evitar problemas de encoding.
        assert "Alvaro Nunez" in kwargs["message"]
        assert "https://app.example.com/reset-password?token=tok123" in kwargs["message"]
        assert kwargs["html_message"]

    def test_smtp_error_propagates(self, settings):
        import smtplib

        user = _user()
        with patch.object(services, "send_mail", side_effect=smtplib.SMTPException("boom")):
            with pytest.raises(smtplib.SMTPException):
                services.send_password_reset_email(user, "tok")


class TestConfirmationEmail:
    def test_sends_confirmation(self):
        with patch.object(services, "send_mail") as send:
            services.send_confirmation_email("new@farm.com", "123456")

        send.assert_called_once()
        assert "123456" in send.call_args.kwargs["message"]

    def test_smtp_error_propagates(self):
        import smtplib

        with patch.object(services, "send_mail", side_effect=smtplib.SMTPException()):
            with pytest.raises(smtplib.SMTPException):
                services.send_confirmation_email("x@x.com", "1")


def test_ascii_safe_strips_accents():
    assert services._ascii_safe("Peña Ñoño") == "Pena Nono"
