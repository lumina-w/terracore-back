import socket
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings

from notifications import webpush

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/x",
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://fcm.googleapis.com.evil.test/x",
        "https://push.services.mozilla.com/x",
        "https://evil.test/x",
        "https://user@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:444/x",
    ],
)
def test_rejects_disallowed_urls(endpoint):
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        with pytest.raises(ValueError):
            webpush.validate_push_endpoint(endpoint)


@pytest.mark.parametrize(
    "host",
    [
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
        "a.notify.windows.com",
        "web.push.apple.com",
    ],
)
def test_accepts_public_allowlisted_hosts(host):
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        assert webpush.validate_push_endpoint(f"https://{host}/x")


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.0.2.1",
        "240.0.0.1",
        "::1",
        "fc00::1",
        "ff02::1",
    ],
)
def test_rejects_non_public_dns_answers(address):
    answers = PUBLIC + [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 443, 0, 0))]
    with patch("notifications.webpush.socket.getaddrinfo", return_value=answers):
        with pytest.raises(ValueError):
            webpush.validate_push_endpoint("https://fcm.googleapis.com/x")


def test_dns_failure_is_rejected():
    with patch("notifications.webpush.socket.getaddrinfo", side_effect=socket.gaierror):
        with pytest.raises(ValueError):
            webpush.validate_push_endpoint("https://fcm.googleapis.com/x")


@override_settings(WEBPUSH_ALLOWED_HOSTS=["push.example.com"])
def test_allowlist_is_configurable():
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        assert webpush.validate_push_endpoint("https://push.example.com/x")
        with pytest.raises(ValueError):
            webpush.validate_push_endpoint("https://fcm.googleapis.com/x")


@override_settings(WEBPUSH_ALLOWED_HOSTS=["127.0.0.1", "localhost"])
@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_literal_ip_and_localhost_cannot_be_allowlisted(host):
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        with pytest.raises(ValueError):
            webpush.validate_push_endpoint(f"https://{host}/x")


def test_invalid_destination_is_rejected_before_send(settings):
    settings.WEBPUSH_ENABLED = True
    settings.WEBPUSH_VAPID_PUBLIC_KEY = "public"
    settings.WEBPUSH_VAPID_PRIVATE_KEY = "private"
    settings.WEBPUSH_VAPID_SUBJECT = "mailto:test@example.com"
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        with pytest.raises(webpush.WebPushError):
            webpush.send_webpush("https://evil.test/x", "", "", {})


def test_connection_pins_validated_address_and_tls_hostname():
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        endpoint = webpush.validate_push_endpoint("https://fcm.googleapis.com/x")
    adapter = webpush.PinnedPushAdapter(endpoint)
    request = MagicMock(url="https://fcm.googleapis.com/x")
    pool = adapter.get_connection_with_tls_context(request, True)
    assert pool.host == "8.8.8.8"
    assert pool.assert_hostname == "fcm.googleapis.com"
    assert pool.conn_kw["server_hostname"] == "fcm.googleapis.com"


@pytest.mark.django_db
def test_subscribe_rejects_private_dns_and_saves_public_dns():
    from accounts.models import User
    from core.models import Tenant
    from notifications.models import WebPushSubscription
    from tests.test_webpush_notifications import SUB_URL, _browser_keys, _client

    tenant = Tenant.objects.create(name="Push security")
    user = User.objects.create_user(
        email="push-security@example.com", password="pass1234", tenant=tenant, role="admin"
    )
    *_, p256dh, auth = _browser_keys()
    body = {
        "endpoint": "https://fcm.googleapis.com/device",
        "keys": {"p256dh": p256dh, "auth": auth},
    }
    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    with patch("notifications.webpush.socket.getaddrinfo", return_value=private):
        response = _client(user).post(SUB_URL, body, format="json")
    assert response.status_code == 400
    assert not WebPushSubscription.objects.exists()
    with patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC):
        response = _client(user).post(SUB_URL, body, format="json")
    assert response.status_code == 201
    assert WebPushSubscription.objects.filter(endpoint=body["endpoint"]).exists()


@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_send_revalidates_dns_and_rejects_redirects(settings, status_code):
    settings.WEBPUSH_ENABLED = True
    settings.WEBPUSH_VAPID_PUBLIC_KEY = "public"
    settings.WEBPUSH_VAPID_PRIVATE_KEY = "private"
    settings.WEBPUSH_VAPID_SUBJECT = "mailto:test@example.com"
    endpoint = "https://fcm.googleapis.com/device"
    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]
    with (
        patch("notifications.webpush.socket.getaddrinfo", return_value=private),
        patch("requests.Session.post") as post,
    ):
        with pytest.raises(webpush.WebPushError):
            webpush.send_webpush(endpoint, "", "", {})
        post.assert_not_called()
    with (
        patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC),
        patch("notifications.webpush.encrypt_payload", return_value=b"body"),
        patch("notifications.webpush.build_vapid_authorization", return_value="vapid"),
        patch("requests.Session.post", return_value=MagicMock(status_code=status_code)) as post,
    ):
        with pytest.raises(webpush.WebPushError):
            webpush.send_webpush(endpoint, "", "", {})
        assert post.call_args.kwargs["allow_redirects"] is False
        assert post.call_args.kwargs["timeout"] == 5


def test_send_disables_proxies_and_uses_pinned_connection(settings):
    settings.WEBPUSH_ENABLED = True
    settings.WEBPUSH_VAPID_PUBLIC_KEY = "public"
    settings.WEBPUSH_VAPID_PRIVATE_KEY = "private"
    settings.WEBPUSH_VAPID_SUBJECT = "mailto:test@example.com"
    session = MagicMock()
    session.__enter__.return_value = session
    session.post.return_value.status_code = 201
    with (
        patch("notifications.webpush.socket.getaddrinfo", return_value=PUBLIC),
        patch("notifications.webpush.encrypt_payload", return_value=b"body"),
        patch("notifications.webpush.build_vapid_authorization", return_value="vapid"),
        patch("notifications.webpush.requests.Session", return_value=session),
    ):
        assert webpush.send_webpush("https://fcm.googleapis.com/device", "", "", {}) == 201
    assert session.trust_env is False
    adapter = session.mount.call_args.args[1]
    assert adapter.pool.host == "8.8.8.8"
    assert adapter.pool.assert_hostname == "fcm.googleapis.com"
    assert session.post.call_args.kwargs["headers"]["Host"] == "fcm.googleapis.com"
