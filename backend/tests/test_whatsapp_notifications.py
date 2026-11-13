"""WhatsApp: cliente de Meta (HTTP mockeado), opt-in, preferencias y envío."""

from unittest.mock import MagicMock, patch

import pytest
import requests
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from notifications import services, tasks, whatsapp
from notifications.models import (
    TENANT_WIDE,
    Notification,
    NotificationPreference,
    notify_admins,
)

PREFS_URL = "/api/v1/notifications/preferences/"
WA = {
    "WHATSAPP_ENABLED": True,
    "WHATSAPP_ACCESS_TOKEN": "tok-secret-123",
    "WHATSAPP_PHONE_NUMBER_ID": "555",
    "WHATSAPP_API_VERSION": "v21.0",
}


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="FarmWA")
    admin = User.objects.create_user(
        email="a@wa.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        phone="+57 3001234567",
    )
    op = User.objects.create_user(
        email="o@wa.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    ro = User.objects.create_user(
        email="r@wa.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.READONLY,
        phone="+57 3009999999",
    )
    return tenant, admin, op, ro


def _resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body if body is not None else {"messages": [{"id": "wamid.1"}]}
    return r


def _note(tenant, user, ntype=Notification.Type.STOCK_CRITICO, read=False):
    return Notification.objects.create(
        tenant=tenant,
        recipient=user,
        type=ntype,
        titulo="Stock crítico: Sal",
        message="Sal tiene 1 kg",
        read=read,
    )


def test_phone_helpers():
    assert whatsapp.normalize_phone("+57 3001234567") == "+573001234567"
    assert whatsapp.normalize_phone("3001234567") is None
    assert whatsapp.normalize_phone("") is None
    assert whatsapp.mask_phone("+57 3001234567") == "+57 ******4567"
    assert whatsapp.mask_phone("basura") == ""


def test_not_configured_fails_closed():
    assert whatsapp.is_configured() is False
    with patch("notifications.whatsapp.requests.post") as post:
        with pytest.raises(whatsapp.WhatsAppError):
            whatsapp.send_template("+573001234567", "t", ["a", "b"])
        post.assert_not_called()


@override_settings(**WA)
def test_send_template_builds_request():
    with patch("notifications.whatsapp.requests.post", return_value=_resp()) as post:
        wamid = whatsapp.send_template("+573001234567", "terracore_alerta", ["Hola\n\n  x", "b"])
    assert wamid == "wamid.1"
    url = post.call_args.args[0]
    assert url == "https://graph.facebook.com/v21.0/555/messages"
    kwargs = post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer tok-secret-123"
    assert kwargs["json"]["to"] == "573001234567"
    params = kwargs["json"]["template"]["components"][0]["parameters"]
    assert params[0]["text"] == "Hola x"


@override_settings(**WA)
@pytest.mark.parametrize("status,retryable", [(400, False), (401, False), (429, True), (503, True)])
def test_send_template_error_classification(status, retryable):
    with patch(
        "notifications.whatsapp.requests.post",
        return_value=_resp(status, {"error": {"code": 190}}),
    ):
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "t", ["a", "b"])
    assert exc.value.retryable is retryable
    assert "tok-secret-123" not in str(exc.value)


@override_settings(**WA)
def test_network_error_is_retryable_and_hides_details():
    with patch(
        "notifications.whatsapp.requests.post",
        side_effect=requests.ConnectionError("https://x/555?token=tok-secret-123"),
    ):
        with pytest.raises(whatsapp.WhatsAppError) as exc:
            whatsapp.send_template("+573001234567", "t", ["a", "b"])
    assert exc.value.retryable is True
    assert "tok-secret" not in str(exc.value)


def test_preferences_default_off(farm):
    _, admin, *_ = farm
    data = _client(admin).get(PREFS_URL).json()
    assert data["whatsapp_enabled"] is False
    assert data["whatsapp_active"] is False
    assert data["phone_masked"] == "+57 ******4567"
    assert data["phone_valid"] is True
    assert {c["key"] for c in data["categories"]} >= {"stock", "vaccines"}
    assert "3001234567" not in str(data)


def test_enable_requires_valid_phone(farm):
    _, _, op, _ = farm
    r = _client(op).patch(PREFS_URL, {"whatsapp_enabled": True}, format="json")
    assert r.status_code == 400
    assert "phone" in r.json()["errors"]
    assert "detail" in r.json()


def test_readonly_cannot_enable(farm):
    *_, ro = farm
    r = _client(ro).patch(PREFS_URL, {"whatsapp_enabled": True}, format="json")
    assert r.status_code == 400


def test_enable_records_consent_and_categories(farm):
    _, admin, *_ = farm
    c = _client(admin)
    r = c.patch(
        PREFS_URL, {"whatsapp_enabled": True, "whatsapp_categories": ["stock"]}, format="json"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["whatsapp_active"] is True and body["whatsapp_categories"] == ["stock"]
    pref = NotificationPreference.objects.get(user=admin)
    assert pref.whatsapp_consent_at and pref.whatsapp_consent_phone == "+573001234567"
    bad = c.patch(PREFS_URL, {"whatsapp_categories": ["nope"]}, format="json")
    assert bad.status_code == 400
    off = c.patch(PREFS_URL, {"whatsapp_enabled": False}, format="json").json()
    assert off["whatsapp_enabled"] is False


def test_preferences_requires_auth(db):
    assert APIClient().get(PREFS_URL).status_code in (401, 403)


def _opt_in(user, categories=None):
    pref = NotificationPreference.objects.create(
        tenant=user.tenant,
        user=user,
        whatsapp_enabled=True,
        whatsapp_consent_phone=whatsapp.normalize_phone(user.phone) or "",
    )
    if categories is not None:
        pref.whatsapp_categories = categories
        pref.save()
    return pref


@override_settings(**WA)
def test_send_only_when_opted_in(farm):
    tenant, admin, *_ = farm
    n = _note(tenant, admin)
    with patch("notifications.whatsapp.requests.post", return_value=_resp()) as post:
        assert services.send_whatsapp_for(n.pk) == "skipped"
        post.assert_not_called()
        _opt_in(admin)
        assert services.send_whatsapp_for(n.pk) == "sent"
        assert post.call_count == 1
        # Idempotente: no se reenvía.
        assert services.send_whatsapp_for(n.pk) == "skipped"
        assert post.call_count == 1
    n.refresh_from_db()
    assert n.whatsapp_sent_at is not None


@override_settings(**WA)
def test_skips_wrong_category_read_changed_phone_and_activity(farm):
    tenant, admin, *_ = farm
    _opt_in(admin, categories=["vaccines"])
    with patch("notifications.whatsapp.requests.post", return_value=_resp()) as post:
        assert services.send_whatsapp_for(_note(tenant, admin).pk) == "skipped"
        vac = _note(tenant, admin, Notification.Type.VACUNA_VENCIDA, read=True)
        assert services.send_whatsapp_for(vac.pk) == "skipped"
        act = _note(tenant, admin, Notification.Type.ANIMAL_CREATED)
        assert services.send_whatsapp_for(act.pk) == "skipped"
        ok = _note(tenant, admin, Notification.Type.VACUNA_VENCIDA)
        admin.phone = "+57 3110000000"
        admin.save()
        assert services.send_whatsapp_for(ok.pk) == "skipped"
        post.assert_not_called()


@override_settings(**WA)
def test_notify_admins_dispatches_only_eligible(farm, django_capture_on_commit_callbacks):
    tenant, admin, op, _ = farm
    _opt_in(admin)
    with patch.object(tasks.send_whatsapp_notification, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            notify_admins(
                tenant,
                None,
                Notification.Type.STOCK_CRITICO,
                "msg",
                titulo="t",
                facility_id=TENANT_WIDE,
            )
            notify_admins(
                tenant, None, Notification.Type.ANIMAL_CREATED, "msg", facility_id=TENANT_WIDE
            )
    # 2 copias de la alerta (admin y operario) se encolan; la actividad no.
    assert delay.call_count == 2
    with patch("notifications.whatsapp.requests.post", return_value=_resp()) as post:
        for n in Notification.objects.filter(type=Notification.Type.STOCK_CRITICO):
            services.send_whatsapp_for(n.pk)
    assert post.call_count == 1  # solo el admin con opt-in


def test_dispatch_disabled_is_noop(farm):
    tenant, admin, *_ = farm
    _opt_in(admin)
    with patch.object(tasks.send_whatsapp_notification, "delay") as delay:
        notify_admins(tenant, None, Notification.Type.STOCK_CRITICO, "msg", facility_id=TENANT_WIDE)
    delay.assert_not_called()


@override_settings(**WA)
def test_task_retries_transient_and_gives_up_on_permanent(farm):
    tenant, admin, *_ = farm
    _opt_in(admin)
    n = _note(tenant, admin)
    with patch(
        "notifications.services.whatsapp.send_template",
        side_effect=whatsapp.WhatsAppError("x", retryable=True),
    ):
        with patch.object(
            tasks.send_whatsapp_notification, "retry", side_effect=RuntimeError("retry")
        ) as retry:
            with pytest.raises(RuntimeError):
                tasks.send_whatsapp_notification.apply(args=[str(n.pk)], throw=True)
            assert retry.call_args.kwargs["countdown"] == 60
    with patch(
        "notifications.services.whatsapp.send_template",
        side_effect=whatsapp.WhatsAppError("x", retryable=False),
    ):
        assert tasks.send_whatsapp_notification.apply(args=[str(n.pk)]).result == "failed"


@override_settings(**WA)
def test_author_copy_is_unread_but_never_goes_to_whatsapp(farm):
    tenant, admin, *_ = farm
    _opt_in(admin)
    notify_admins(
        tenant,
        admin,
        Notification.Type.STOCK_CRITICO,
        "msg",
        titulo="t",
        facility_id=TENANT_WIDE,
    )
    own = Notification.objects.get(recipient=admin, type=Notification.Type.STOCK_CRITICO)
    assert own.read is False
    with patch("notifications.whatsapp.requests.post", return_value=_resp()) as post:
        assert services.send_whatsapp_for(own.pk) == "skipped"
        post.assert_not_called()
