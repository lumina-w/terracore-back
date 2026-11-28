"""Web Push (PWA instalada): VAPID ES256, cifrado aes128gcm (RFC 8291), suscripción y envío."""

import os
import socket
import struct
from unittest.mock import MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from notifications import services, tasks, webpush
from notifications.models import (
    TENANT_WIDE,
    Notification,
    WebPushSubscription,
    notify_admins,
)

PREFS_URL = "/api/v1/notifications/preferences/"
SUB_URL = "/api/v1/notifications/webpush/subscribe/"
UNSUB_URL = "/api/v1/notifications/webpush/unsubscribe/"

VAPID_PUB, VAPID_PRV = webpush.generate_vapid_keypair()
WP_SETTINGS = {
    "WEBPUSH_ENABLED": True,
    "WEBPUSH_VAPID_PUBLIC_KEY": VAPID_PUB,
    "WEBPUSH_VAPID_PRIVATE_KEY": VAPID_PRV,
    "WEBPUSH_VAPID_SUBJECT": "mailto:noreply@terracoreapp.co",
}


@pytest.fixture(autouse=True)
def public_push_dns():
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    with patch("notifications.webpush.socket.getaddrinfo", return_value=answer):
        yield


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _browser_keys():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    auth_bytes = os.urandom(16)
    return (
        priv,
        pub_bytes,
        auth_bytes,
        webpush.b64url_encode(pub_bytes),
        webpush.b64url_encode(auth_bytes),
    )


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="FarmWP")
    admin = User.objects.create_user(
        email="admin@wp.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    ro = User.objects.create_user(
        email="ro@wp.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.READONLY,
    )
    return tenant, admin, ro


@override_settings(**WP_SETTINGS)
def test_vapid_jwt_and_rfc8291_encryption_roundtrip():
    ua_priv, ua_pub_bytes, auth_bytes, p256dh_b64, auth_b64 = _browser_keys()
    plaintext = b'{"title":"Stock critico","body":"Sal tiene 1 kg"}'
    encrypted = webpush.encrypt_payload(plaintext, p256dh_b64, auth_b64)

    # RFC 8291 header: 16B salt + 4B rs + 1B idlen (65) + 65B server ephemeral pubkey = 86B
    salt = encrypted[:16]
    (rs,) = struct.unpack(">I", encrypted[16:20])
    idlen = encrypted[20]
    assert rs == 4096 and idlen == 65
    as_pub_bytes = encrypted[21:86]
    ciphertext = encrypted[86:]

    as_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
    shared = ua_priv.exchange(ec.ECDH(), as_pub)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_bytes,
        info=b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes,
    ).derive(shared)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)
    decrypted = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert decrypted.endswith(b"\x02")
    assert decrypted[:-1] == plaintext

    auth_header = webpush.build_vapid_authorization("https://fcm.googleapis.com/fcm/send/abc")
    assert auth_header.startswith("vapid t=")
    token = auth_header.split("vapid t=")[1].split(", k=")[0]
    vapid_pub = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), webpush.b64url_decode(VAPID_PUB)
    )
    claims = jwt.decode(
        token,
        vapid_pub,
        algorithms=["ES256"],
        audience="https://fcm.googleapis.com",
    )
    assert claims["sub"] == "mailto:noreply@terracoreapp.co"


@override_settings(**WP_SETTINGS)
def test_subscribe_unsubscribe_and_preferences(farm):
    _, admin, ro = farm
    *_, p256dh, auth = _browser_keys()
    endpoint = "https://fcm.googleapis.com/fcm/send/device-1"

    # Readonly no puede suscribirse
    r_ro = _client(ro).post(
        SUB_URL,
        {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        format="json",
    )
    assert r_ro.status_code == 400

    # Endpoint no HTTPS rechazado
    r_http = _client(admin).post(
        SUB_URL,
        {"endpoint": "http://insecure.example.com/push", "keys": {"p256dh": p256dh, "auth": auth}},
        format="json",
    )
    assert r_http.status_code == 400

    # Suscripción válida activa webpush_enabled y devuelve el estado actualizado
    c = _client(admin)
    r_ok = c.post(
        SUB_URL,
        {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        format="json",
    )
    assert r_ok.status_code == 201
    body = r_ok.json()
    assert body["webpush_available"] is True
    assert body["webpush_enabled"] is True
    assert body["webpush_active"] is True
    assert body["webpush_subscriptions_count"] == 1
    assert body["webpush_vapid_public_key"] == VAPID_PUB

    # Cambiar categorías de Web Push por PATCH
    r_cat = c.patch(PREFS_URL, {"webpush_categories": ["stock"]}, format="json")
    assert r_cat.status_code == 200
    assert r_cat.json()["webpush_categories"] == ["stock"]

    # Desuscribir dispositivo apaga webpush_enabled cuando ya no quedan dispositivos
    r_unsub = c.post(UNSUB_URL, {"endpoint": endpoint}, format="json")
    assert r_unsub.status_code == 200
    assert r_unsub.json()["webpush_subscriptions_count"] == 0
    assert r_unsub.json()["webpush_active"] is False
    assert r_unsub.json()["webpush_enabled"] is False


@override_settings(**WP_SETTINGS)
def test_send_webpush_and_prune_gone_subscriptions(farm, django_capture_on_commit_callbacks):
    tenant, admin, _ = farm
    *_, p256dh, auth = _browser_keys()
    c = _client(admin)
    c.post(
        SUB_URL,
        {
            "endpoint": "https://fcm.googleapis.com/fcm/send/live",
            "keys": {"p256dh": p256dh, "auth": auth},
        },
        format="json",
    )
    c.post(
        SUB_URL,
        {
            "endpoint": "https://fcm.googleapis.com/fcm/send/gone",
            "keys": {"p256dh": p256dh, "auth": auth},
        },
        format="json",
    )
    assert WebPushSubscription.objects.filter(user=admin).count() == 2

    with patch.object(tasks.send_webpush_notification, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            notify_admins(
                tenant,
                None,
                Notification.Type.STOCK_CRITICO,
                "Sal tiene 1 kg",
                titulo="Stock crítico: Sal",
                facility_id=TENANT_WIDE,
            )
    assert delay.call_count == 1
    note = Notification.objects.get(recipient=admin, type=Notification.Type.STOCK_CRITICO)

    def fake_post(url, **kwargs):
        resp = MagicMock()
        resp.status_code = 410 if url.endswith("/gone") else 201
        return resp

    with patch("notifications.webpush.requests.Session.post", side_effect=fake_post) as post:
        assert services.send_webpush_for(note.pk) == "sent"
        assert post.call_count == 2
        # Idempotente: no se reenvía
        assert services.send_webpush_for(note.pk) == "skipped"

    note.refresh_from_db()
    assert note.webpush_sent_at is not None
    # La suscripción que respondió 410 fue eliminada automáticamente
    remaining = list(
        WebPushSubscription.objects.filter(user=admin).values_list("endpoint", flat=True)
    )
    assert remaining == ["https://fcm.googleapis.com/fcm/send/live"]
