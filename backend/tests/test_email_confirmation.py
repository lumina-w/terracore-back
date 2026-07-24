import pytest
from rest_framework.test import APIClient

from accounts.models import EmailConfirmationToken, User
from core.models import Tenant

CONFIRM_URL = "/api/v1/auth/confirm-email/"


def _pending_user(email="pending@t.com"):
    tenant = Tenant.objects.create(name="T")
    user = User.objects.create_user(
        email=email, password="Str0ng!passw0rd", tenant=tenant, is_active=False
    )
    return user, EmailConfirmationToken.create_for_user(user)


@pytest.mark.django_db
class TestConfirmEmailRequiresEmail:
    """El código solo vale contra la cuenta a la que se emitió."""

    def test_correct_email_and_code_activates_and_returns_tokens(self):
        user, token = _pending_user()
        resp = APIClient().post(
            CONFIRM_URL, {"email": user.email, "code": token.code}
        )
        assert resp.status_code == 200
        assert "access" in resp.data and "refresh" in resp.data
        user.refresh_from_db()
        assert user.is_active is True

    def test_code_alone_is_rejected(self):
        _, token = _pending_user()
        resp = APIClient().post(CONFIRM_URL, {"code": token.code})
        assert resp.status_code == 400
        assert "access" not in resp.data

    def test_valid_code_of_another_account_is_rejected(self):
        victim, victim_token = _pending_user("victim@t.com")
        attacker, _ = _pending_user("attacker@t.com")
        resp = APIClient().post(
            CONFIRM_URL, {"email": attacker.email, "code": victim_token.code}
        )
        assert resp.status_code == 400
        victim.refresh_from_db()
        assert victim.is_active is False


@pytest.mark.django_db
class TestConfirmEmailBruteForce:
    def test_token_burns_after_max_attempts(self):
        user, token = _pending_user()
        client = APIClient()
        wrong = "000000" if token.code != "000000" else "111111"

        for _ in range(EmailConfirmationToken.MAX_ATTEMPTS):
            assert client.post(
                CONFIRM_URL, {"email": user.email, "code": wrong}
            ).status_code == 400

        # El código correcto ya no sirve: el token quedó quemado.
        resp = client.post(CONFIRM_URL, {"email": user.email, "code": token.code})
        assert resp.status_code == 400
        user.refresh_from_db()
        assert user.is_active is False

    def test_failed_attempts_are_persisted(self):
        user, token = _pending_user()
        wrong = "000000" if token.code != "000000" else "111111"
        APIClient().post(CONFIRM_URL, {"email": user.email, "code": wrong})
        token.refresh_from_db()
        assert token.attempts == 1


@pytest.mark.django_db
class TestConfirmEmailDoesNotLeak:
    def test_unknown_email_same_error_as_wrong_code(self):
        user, token = _pending_user()
        wrong = "000000" if token.code != "000000" else "111111"
        unknown = APIClient().post(
            CONFIRM_URL, {"email": "ghost@nowhere.com", "code": wrong}
        )
        bad_code = APIClient().post(
            CONFIRM_URL, {"email": user.email, "code": wrong}
        )
        assert unknown.status_code == bad_code.status_code == 400
        assert unknown.data == bad_code.data


@pytest.mark.django_db
class TestConfirmationCodeGeneration:
    def test_code_is_six_digits(self):
        _, token = _pending_user()
        assert len(token.code) == 6
        assert token.code.isdigit()

    def test_regenerating_replaces_previous_token(self):
        user, first = _pending_user()
        second = EmailConfirmationToken.create_for_user(user)
        assert EmailConfirmationToken.objects.filter(user=user).count() == 1
        assert EmailConfirmationToken.objects.filter(pk=first.pk).first() is None
        assert second.attempts == 0
