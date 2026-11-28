import logging
from unittest.mock import patch

import pytest
import requests
from django.core import mail
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Tenant

REGISTER = "/api/v1/auth/register/"
LOGIN = "/api/v1/auth/login/"
FORGOT = "/api/v1/auth/forgot-password/"
BODY = {
    "email": "new@example.com",
    "password": "ValidPass1!",
    "full_name": "Test User",
    "farm_name": "Test Farm",
    "accept_terms": True,
}


@pytest.mark.django_db
@pytest.mark.parametrize("active", [True, False])
def test_register_existing_and_new_have_identical_response(active, mailoutbox):
    tenant = Tenant.objects.create(name="Existing")
    user = User.objects.create_user(
        email="existing@example.com", password="OldPass1!", tenant=tenant, is_active=active
    )
    client = APIClient()
    existing = client.post(REGISTER, {**BODY, "email": "EXISTING@example.com"}, format="json")
    new = client.post(REGISTER, BODY, format="json")
    assert existing.status_code == new.status_code == 201
    assert existing.data == new.data
    assert User.objects.by_email(user.email).count() == 1
    assert len(mail.outbox) == 2
    assert mail.outbox[0].to == [user.email]
    user.refresh_from_db()
    assert user.check_password("OldPass1!")
    assert user.is_active is active


@pytest.mark.django_db
@pytest.mark.parametrize("extra", [{"license_code": "INVALID"}, {"referral_code": "INVALID"}])
def test_invalid_registration_codes_do_not_reveal_email(extra):
    tenant = Tenant.objects.create(name="Existing")
    User.objects.create_user(email="existing@example.com", password="OldPass1!", tenant=tenant)
    client = APIClient()
    existing = client.post(
        REGISTER, {**BODY, **extra, "email": "existing@example.com"}, format="json"
    )
    missing = client.post(REGISTER, {**BODY, **extra, "email": "absent@example.com"}, format="json")
    assert existing.status_code == missing.status_code
    assert existing.data == missing.data


@pytest.mark.django_db
def test_login_and_recovery_do_not_distinguish_accounts():
    tenant = Tenant.objects.create(name="Existing")
    User.objects.create_user(email="active@example.com", password="OldPass1!", tenant=tenant)
    User.objects.create_user(
        email="inactive@example.com", password="OldPass1!", tenant=tenant, is_active=False
    )
    client = APIClient()
    logins = [
        client.post(LOGIN, {"email": email, "password": "WrongPass1!"}, format="json")
        for email in ("active@example.com", "inactive@example.com", "missing@example.com")
    ]
    assert len({(r.status_code, str(r.data)) for r in logins}) == 1
    resets = [
        client.post(FORGOT, {"email": email}, format="json")
        for email in ("active@example.com", "inactive@example.com", "missing@example.com")
    ]
    assert len({(r.status_code, str(r.data)) for r in resets}) == 1


def test_google_request_failure_never_logs_access_token(caplog):
    from accounts.serializers import GoogleOAuthSerializer

    secret = "sensitive-google-token-123"
    error = requests.RequestException(f"request included {secret}")
    with (
        caplog.at_level(logging.ERROR),
        patch("accounts.serializers.http_requests.get", side_effect=error),
    ):
        with pytest.raises(Exception):
            GoogleOAuthSerializer()._google_get(
                "https://example.com", params={"access_token": secret}
            )
    assert secret not in caplog.text


@pytest.mark.django_db
def test_reset_email_failure_never_logs_token(caplog):
    from accounts import services

    tenant = Tenant.objects.create(name="T")
    user = User.objects.create_user(email="x@example.com", password="OldPass1!", tenant=tenant)
    secret = "sensitive-reset-token-123"
    with (
        caplog.at_level(logging.ERROR),
        patch.object(services, "send_mail", side_effect=RuntimeError(secret)),
    ):
        with pytest.raises(RuntimeError):
            services.send_password_reset_email(user, secret)
    assert secret not in caplog.text


def test_payment_gateway_errors_never_log_or_return_secrets(caplog):
    from unittest.mock import MagicMock

    from billing import wompi_service

    secret = "custom-card-secret-987"
    response = MagicMock(status_code=422)
    response.json.return_value = {
        "error": {
            "type": "INPUT_VALIDATION_ERROR",
            "reason": secret,
            "messages": {"token": [secret], "card": ["4111111111111111"]},
        }
    }
    response.raise_for_status.side_effect = requests.HTTPError(secret, response=response)
    with (
        caplog.at_level(logging.ERROR),
        patch.object(wompi_service.requests, "post", return_value=response),
    ):
        with pytest.raises(wompi_service.WompiError) as error:
            wompi_service._request("POST", "/payment_sources", {})
    assert secret not in caplog.text
    assert secret not in str(error.value)
    assert "4111111111111111" not in caplog.text


def test_payment_gateway_network_exception_does_not_log_secret(caplog):
    from billing import wompi_service

    secret = "private-key-error-987"
    with (
        caplog.at_level(logging.ERROR),
        patch.object(wompi_service.requests, "post", side_effect=requests.ConnectionError(secret)),
    ):
        with pytest.raises(wompi_service.WompiError):
            wompi_service._request("POST", "/payment_sources", {})
    assert secret not in caplog.text


@pytest.mark.django_db
def test_registration_mail_failure_response_does_not_reveal_account(caplog):
    tenant = Tenant.objects.create(name="Existing")
    User.objects.create_user(email="existing@example.com", password="OldPass1!", tenant=tenant)
    secret = "smtp-secret-in-exception"
    client = APIClient()
    with (
        caplog.at_level(logging.ERROR),
        patch("accounts.services.send_mail", side_effect=RuntimeError(secret)),
    ):
        existing = client.post(REGISTER, {**BODY, "email": "existing@example.com"}, format="json")
        missing = client.post(REGISTER, {**BODY, "email": "absent@example.com"}, format="json")
    assert existing.status_code == missing.status_code == 500
    assert existing.data == missing.data
    assert secret not in caplog.text
    assert not User.objects.by_email("absent@example.com").exists()


@pytest.mark.django_db
def test_token_generation_failure_does_not_log_exception(caplog):
    from accounts import services

    tenant = Tenant.objects.create(name="Tenant")
    user = User.objects.create_user(email="token@example.com", password="OldPass1!", tenant=tenant)
    secret = "generated-token-secret-987"
    with (
        caplog.at_level(logging.ERROR),
        patch.object(services.RefreshToken, "for_user", side_effect=RuntimeError(secret)),
    ):
        with pytest.raises(RuntimeError):
            services.generate_tokens_for_user(user)
    assert secret not in caplog.text


@pytest.mark.django_db
def test_sync_does_not_log_invalid_id_contents(caplog):
    from accounts.serializers import CustomTokenObtainPairSerializer

    tenant = Tenant.objects.create(name="Tenant", plan="enterprise")
    user = User.objects.create_user(
        email="sync-log@example.com", password="OldPass1!", tenant=tenant, role="admin"
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    secret = "accidentally-submitted-token-value"
    with caplog.at_level(logging.WARNING):
        response = client.post("/api/v1/sync/", {"suppliers": [{"id": secret}]}, format="json")
    assert response.status_code == 200
    assert response.data["rejected"]
    assert secret not in caplog.text


@pytest.mark.django_db
def test_existing_registration_does_not_consume_license_or_replace_confirmation(mailoutbox):
    from accounts.models import EmailConfirmationToken
    from billing.models import LicenseCode

    tenant = Tenant.objects.create(name="Existing")
    user = User.objects.create_user(
        email="pending@example.com", password="OldPass1!", tenant=tenant, is_active=False
    )
    confirmation = EmailConfirmationToken.create_for_user(user)
    license_code = LicenseCode.objects.create(code="VALIDLICENSE", plan="semilla")
    response = APIClient().post(
        REGISTER, {**BODY, "email": user.email, "license_code": license_code.code}, format="json"
    )
    assert response.status_code == 201
    license_code.refresh_from_db()
    confirmation.refresh_from_db()
    assert not license_code.is_used
    assert confirmation.user_id == user.pk
    assert len(mailoutbox) == 1


@pytest.mark.django_db
def test_demo_seed_does_not_print_password(settings):
    from io import StringIO

    from django.core.management import call_command

    settings.DEBUG = True
    secret = "private-demo-password-987"
    output = StringIO()
    call_command("seed_demo_users", password=secret, stdout=output)
    assert secret not in output.getvalue()
