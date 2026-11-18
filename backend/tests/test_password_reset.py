import secrets

import pytest
from django.core import mail
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import PasswordResetToken, User
from core.models import Tenant

BASE_URL = "/api/v1/auth"


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="Test Tenant")


@pytest.fixture
def active_user(tenant):
    return User.objects.create_user(
        email="active@example.com",
        password="OldPass123!",
        full_name="Active User",
        tenant=tenant,
        role=User.Role.ADMIN,
        is_active=True,
    )


@pytest.fixture
def inactive_user(tenant):
    return User.objects.create_user(
        email="inactive@example.com",
        password="OldPass123!",
        full_name="Inactive User",
        tenant=tenant,
        role=User.Role.READONLY,
        is_active=False,
    )


@pytest.fixture
def client():
    return APIClient()


@pytest.mark.django_db
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_forgot_password_existing_email_returns_200_and_creates_token(client, active_user):
    mail.outbox = []
    resp = client.post(f"{BASE_URL}/forgot-password/", {"email": active_user.email}, format="json")
    assert resp.status_code == 200
    assert resp.data["detail"] == "Si el email existe, te enviamos un enlace de recuperación."
    assert PasswordResetToken.objects.filter(user=active_user).count() == 1
    assert len(mail.outbox) == 1
    assert "reset-password" in mail.outbox[0].body


@pytest.mark.django_db
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_forgot_password_nonexistent_email_returns_200_no_token_created(client):
    mail.outbox = []
    resp = client.post(
        f"{BASE_URL}/forgot-password/", {"email": "nobody@example.com"}, format="json"
    )
    assert resp.status_code == 200
    assert resp.data["detail"] == "Si el email existe, te enviamos un enlace de recuperación."
    assert PasswordResetToken.objects.count() == 0
    assert len(mail.outbox) == 0


@pytest.mark.django_db
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_forgot_password_inactive_user_gets_the_confirmation_code_not_a_reset(
    client, inactive_user
):
    """Una cuenta sin confirmar no tiene qué recuperar: la respuesta es la misma
    de siempre, no se crea un token de recuperación y se le reenvía el código de
    confirmación (antes no recibía nada y no tenía salida)."""
    mail.outbox = []
    resp = client.post(
        f"{BASE_URL}/forgot-password/", {"email": inactive_user.email}, format="json"
    )
    assert resp.status_code == 200
    assert PasswordResetToken.objects.count() == 0
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [inactive_user.email]


@pytest.mark.django_db
def test_reset_password_valid_token_changes_password_and_marks_token_used(client, active_user):
    token_str = secrets.token_hex(32)
    reset_token = PasswordResetToken.objects.create(user=active_user, token=token_str)

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token_str, "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 200
    assert resp.data["detail"] == "Tu contraseña se restableció correctamente."

    active_user.refresh_from_db()
    assert active_user.check_password("NewSecure99!")

    reset_token.refresh_from_db()
    assert reset_token.used_at is not None


@pytest.mark.django_db
def test_reset_password_invalid_token_returns_400(client):
    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": "doesnotexist", "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 400
    assert "inválido" in resp.data["detail"].lower() or "expiró" in resp.data["detail"].lower()


@pytest.mark.django_db
def test_reset_password_expired_token_returns_400(client, active_user):
    token_str = secrets.token_hex(32)
    reset_token = PasswordResetToken.objects.create(user=active_user, token=token_str)
    PasswordResetToken.objects.filter(pk=reset_token.pk).update(
        created_at=timezone.now() - timezone.timedelta(hours=2)
    )

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token_str, "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 400
    assert "inválido" in resp.data["detail"].lower() or "expiró" in resp.data["detail"].lower()


@pytest.mark.django_db
def test_reset_password_used_token_returns_400(client, active_user):
    token_str = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=active_user, token=token_str, used_at=timezone.now())

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token_str, "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_reset_password_weak_password_returns_400(client, active_user):
    token_str = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=active_user, token=token_str)

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token_str, "new_password": "123"},
        format="json",
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_reset_password_invalidates_other_active_tokens_of_same_user(client, active_user):
    token1 = secrets.token_hex(32)
    token2 = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=active_user, token=token1)
    rt2 = PasswordResetToken.objects.create(user=active_user, token=token2)

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token1, "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 200

    rt2.refresh_from_db()
    assert rt2.used_at is not None


@pytest.mark.django_db
def test_reset_password_does_not_invalidate_tokens_of_other_users(client, active_user, tenant):
    other_user = User.objects.create_user(
        email="other@example.com",
        password="OldPass123!",
        full_name="Other User",
        tenant=tenant,
        role=User.Role.READONLY,
        is_active=True,
    )
    token1 = secrets.token_hex(32)
    token_other = secrets.token_hex(32)
    PasswordResetToken.objects.create(user=active_user, token=token1)
    rt_other = PasswordResetToken.objects.create(user=other_user, token=token_other)

    resp = client.post(
        f"{BASE_URL}/reset-password/",
        {"token": token1, "new_password": "NewSecure99!"},
        format="json",
    )
    assert resp.status_code == 200

    rt_other.refresh_from_db()
    assert rt_other.used_at is None
