"""Un correo es la misma persona se escriba como se escriba: minúsculas al
crear y búsqueda sin distinguir mayúsculas al encontrar, en registro,
confirmación, reenvío, login, recuperación y Google. Las cuentas anteriores,
guardadas con mayúsculas, siguen funcionando."""

from unittest.mock import patch

import pytest
from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import EmailConfirmationToken, PasswordResetToken, User
from core.models import Tenant

pytestmark = pytest.mark.django_db

BASE = "/api/v1/auth"
PASSWORD = "ValidPass1!"
LOCMEM = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


def _legacy_user(email="Ana.Ruiz@Example.com", **kw):
    """Cuenta de antes de la normalización: se guarda tal cual, con mayúsculas
    en la parte local (el manager de hoy la bajaría)."""
    tenant = Tenant.objects.create(name="Finca Legacy")
    user = User.objects.create_user(email="tmp@x.com", password=PASSWORD, tenant=tenant, **kw)
    User.objects.filter(pk=user.pk).update(email=email)
    user.refresh_from_db()
    assert user.email == email
    return user


def test_create_user_lowercases_the_whole_address():
    user = User.objects.create_user(email="  Ana.RUIZ@Example.COM ", password=PASSWORD)
    assert user.email == "ana.ruiz@example.com"


class TestRegister:
    PAYLOAD = {
        "email": "Nueva.Persona@Example.com",
        "password": PASSWORD,
        "full_name": "Nueva Persona",
        "farm_name": "Finca Nueva",
    }

    @LOCMEM
    def test_stores_lowercase_and_confirmation_works_with_any_case(self):
        mail.outbox = []
        resp = APIClient().post(f"{BASE}/register/", self.PAYLOAD, format="json")
        assert resp.status_code == 201, resp.data
        user = User.objects.get(email="nueva.persona@example.com")
        assert mail.outbox[0].to == ["nueva.persona@example.com"]

        code = EmailConfirmationToken.objects.get(user=user).code
        # El usuario teclea el correo con mayúsculas al confirmar: antes fallaba.
        resp = APIClient().post(
            f"{BASE}/confirm-email/", {"email": "NUEVA.persona@example.com", "code": code}
        )
        assert resp.status_code == 200, resp.data
        user.refresh_from_db()
        assert user.is_active

    def test_duplicate_is_detected_whatever_the_case(self):
        APIClient().post(f"{BASE}/register/", self.PAYLOAD, format="json")
        again = {**self.PAYLOAD, "email": "nueva.persona@EXAMPLE.com"}
        resp = APIClient().post(f"{BASE}/register/", again, format="json")
        # Detected without revealing it (no user enumeration): no second account,
        # the same answer as a new email.
        assert resp.status_code == 201
        assert User.objects.filter(email__iexact="nueva.persona@example.com").count() == 1

    def test_duplicate_of_a_legacy_mixed_case_account_is_detected(self):
        _legacy_user("Ana.Ruiz@Example.com")
        payload = {**self.PAYLOAD, "email": "ana.ruiz@example.com"}
        resp = APIClient().post(f"{BASE}/register/", payload, format="json")
        assert resp.status_code == 201
        assert User.objects.filter(email__iexact="ana.ruiz@example.com").count() == 1


class TestLegacyAccountsKeepWorking:
    def test_login_with_the_stored_case_and_with_lowercase(self):
        user = _legacy_user(is_active=True)
        for typed in (user.email, user.email.lower(), "ANA.RUIZ@example.com"):
            resp = APIClient().post(f"{BASE}/login/", {"email": typed, "password": PASSWORD})
            assert resp.status_code == 200, (typed, resp.data)

    def test_login_prefers_the_exact_match_when_two_rows_differ_by_case(self):
        a = _legacy_user("Ana@Example.com", is_active=True)
        b = _legacy_user("ana@example.com", is_active=True)
        assert User.objects.get_by_natural_key("ana@example.com").pk == b.pk
        assert User.objects.get_by_natural_key("Ana@Example.com").pk == a.pk

    def test_confirm_and_resend_find_a_mixed_case_account(self):
        user = _legacy_user(is_active=False)
        token = EmailConfirmationToken.create_for_user(user)
        with LOCMEM:
            mail.outbox = []
            resp = APIClient().post(
                f"{BASE}/resend-confirmation/", {"email": "ana.ruiz@example.com"}
            )
            assert resp.status_code == 200
            assert len(mail.outbox) == 1
        token = EmailConfirmationToken.objects.get(user=user)
        resp = APIClient().post(
            f"{BASE}/confirm-email/", {"email": "ana.ruiz@example.com", "code": token.code}
        )
        assert resp.status_code == 200, resp.data

    @LOCMEM
    def test_forgot_password_finds_a_mixed_case_account(self):
        user = _legacy_user(is_active=True)
        mail.outbox = []
        resp = APIClient().post(f"{BASE}/forgot-password/", {"email": "ana.ruiz@example.com"})
        assert resp.status_code == 200
        assert PasswordResetToken.objects.filter(user=user).count() == 1
        assert len(mail.outbox) == 1


class TestUnconfirmedAccountWayOut:
    @LOCMEM
    def test_forgot_password_resends_the_code_and_answers_the_same(self):
        user = _legacy_user("pending@example.com", is_active=False)
        mail.outbox = []
        known = APIClient().post(f"{BASE}/forgot-password/", {"email": user.email})
        unknown = APIClient().post(f"{BASE}/forgot-password/", {"email": "nadie@example.com"})
        assert known.status_code == unknown.status_code == 200
        assert known.data == unknown.data
        assert len(mail.outbox) == 1
        code = EmailConfirmationToken.objects.get(user=user).code
        assert code in mail.outbox[0].body
        assert not PasswordResetToken.objects.exists()


class TestGoogle:
    def test_google_signs_into_a_legacy_mixed_case_account_instead_of_a_second_one(self, settings):
        settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = ["terracore.apps.googleusercontent.com"]
        user = _legacy_user("Ana.Ruiz@Gmail.com", is_active=True)

        class _R:
            status_code = 200

            def __init__(self, payload):
                self._p = payload

            def json(self):
                return self._p

        def _get(url, **kw):
            if "tokeninfo" in url:
                return _R(
                    {
                        "aud": "terracore.apps.googleusercontent.com",
                        "email": "ANA.ruiz@gmail.com",
                        "email_verified": "true",
                    }
                )
            return _R({"name": "Ana Ruiz"})

        with patch("accounts.serializers.http_requests.get", _get):
            resp = APIClient().post(f"{BASE}/google/", {"access_token": "t"})
        assert resp.status_code == 200, resp.data
        assert User.objects.filter(email__iexact="ana.ruiz@gmail.com").count() == 1
        assert User.objects.get(email__iexact="ana.ruiz@gmail.com").pk == user.pk
