"""Cliente Web Push (RFC 8030, RFC 8291 `aes128gcm` y RFC 8292 VAPID `ES256`).

Usa únicamente `cryptography`, `PyJWT` y `requests` (ya presentes en el proyecto)
para cifrar el payload con ECDH P-256 + HKDF-SHA256 + AES-128-GCM y firmar el
token VAPID. Nunca escribe llaves privadas ni endpoints completos en los logs.
"""

import base64
import ipaddress
import json
import logging
import os
import socket
import struct
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import jwt
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3 import HTTPSConnectionPool

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 5
_DEFAULT_TTL = 86400
_RECORD_SIZE = 4096


class WebPushError(Exception):
    """Fallo al enviar un Web Push.

    `retryable`: error transitorio (red, 429, 5xx).
    `gone`: la suscripción ya no existe (404 o 410) y debe borrarse.
    """

    def __init__(self, message, *, retryable=False, gone=False, status_code=None):
        super().__init__(message)
        self.retryable = retryable
        self.gone = gone
        self.status_code = status_code


@dataclass(frozen=True)
class PushDestination:
    url: str
    hostname: str
    address: str


def validate_push_endpoint(endpoint: str) -> PushDestination:
    message = "El endpoint de la suscripción no es válido."
    ep = (endpoint or "").strip()
    try:
        parsed = urlparse(ep)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError(message) from None
    if (
        len(ep) > 1024
        or parsed.scheme != "https"
        or not host
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.fragment
        or host.endswith(".")
        or any(c.isspace() or ord(c) < 32 for c in ep)
    ):
        raise ValueError(message)
    host = host.lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(message)
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError(message)
    allowed = False
    for entry in settings.WEBPUSH_ALLOWED_HOSTS:
        pattern = entry.strip().lower()
        if pattern.startswith("*."):
            allowed |= host.endswith(pattern[1:]) and host != pattern[2:]
        else:
            allowed |= host == pattern
    if not allowed:
        raise ValueError(message)
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    except OSError, ValueError, TypeError, IndexError:
        raise ValueError(message) from None
    if not addresses or any(
        not address.is_global
        or address.is_multicast
        or address.is_reserved
        or address.is_loopback
        or address.is_link_local
        or address.is_private
        or address.is_unspecified
        for address in addresses
    ):
        raise ValueError(message)
    return PushDestination(ep, host, str(addresses[0]))


class PinnedPushAdapter(HTTPAdapter):
    def __init__(self, destination):
        super().__init__()
        self.pool = HTTPSConnectionPool(
            destination.address,
            port=443,
            assert_hostname=destination.hostname,
            server_hostname=destination.hostname,
        )

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        return self.pool

    def close(self):
        self.pool.close()
        super().close()


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    cleaned = (text or "").strip()
    padding = "=" * ((4 - len(cleaned) % 4) % 4)
    return base64.urlsafe_b64decode(cleaned + padding)


def is_configured() -> bool:
    return bool(
        getattr(settings, "WEBPUSH_ENABLED", False)
        and getattr(settings, "WEBPUSH_VAPID_PUBLIC_KEY", "")
        and getattr(settings, "WEBPUSH_VAPID_PRIVATE_KEY", "")
        and getattr(settings, "WEBPUSH_VAPID_SUBJECT", "")
    )


def generate_vapid_keypair() -> tuple[str, str]:
    """Genera un par `(public_key_b64url, private_key_b64url)` P-256 para VAPID."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    private_int = private_key.private_numbers().private_value
    private_bytes = private_int.to_bytes(32, "big")
    return b64url_encode(public_bytes), b64url_encode(private_bytes)


def _load_vapid_private_key(raw_key: str):
    cleaned = (raw_key or "").strip()
    if cleaned.startswith("-----BEGIN"):
        return serialization.load_pem_private_key(cleaned.encode("utf-8"), password=None)
    raw = b64url_decode(cleaned)
    if len(raw) != 32:
        raise ValueError("La llave privada VAPID debe representar un escalar P-256 de 32 bytes.")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def validate_subscription_keys(endpoint: str, p256dh: str, auth: str) -> tuple[str, str, str]:
    """Valida el `endpoint` HTTPS y las llaves `p256dh` y `auth` del navegador."""
    ep = validate_push_endpoint(endpoint).url
    try:
        pub_bytes = b64url_decode(p256dh)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_bytes)
    except Exception as exc:
        raise ValueError("La llave p256dh de la suscripción no es válida.") from exc
    try:
        auth_bytes = b64url_decode(auth)
    except Exception as exc:
        raise ValueError("El secreto auth de la suscripción no es válido.") from exc
    if len(auth_bytes) < 16:
        raise ValueError("El secreto auth de la suscripción debe tener al menos 16 bytes.")
    return ep, b64url_encode(pub_bytes), b64url_encode(auth_bytes)


def encrypt_payload(
    plaintext: bytes, p256dh_b64: str, auth_b64: str, salt: bytes | None = None
) -> bytes:
    """Cifra `plaintext` con `aes128gcm` según RFC 8291."""
    ua_public_bytes = b64url_decode(p256dh_b64)
    ua_public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_bytes)
    auth_secret = b64url_decode(auth_b64)
    salt = salt if salt is not None else os.urandom(16)
    if len(salt) != 16:
        raise ValueError("El salt de aes128gcm debe tener 16 bytes.")

    as_private_key = ec.generate_private_key(ec.SECP256R1())
    as_public_bytes = as_private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = as_private_key.exchange(ec.ECDH(), ua_public_key)

    key_info = b"WebPush: info\x00" + ua_public_bytes + as_public_bytes
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=key_info,
    ).derive(shared_secret)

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

    padded = plaintext + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, padded, None)
    header = (
        salt + struct.pack(">I", _RECORD_SIZE) + bytes([len(as_public_bytes)]) + as_public_bytes
    )
    return header + ciphertext


def build_vapid_authorization(endpoint: str) -> str:
    """Construye la cabecera `Authorization: vapid t=<jwt>, k=<pub>` (RFC 8292)."""
    parsed = urlparse(endpoint)
    if parsed.scheme != "https" or not parsed.netloc:
        raise WebPushError("Endpoint de suscripción inválido.", retryable=False)
    audience = f"{parsed.scheme}://{parsed.netloc}"
    private_key = _load_vapid_private_key(settings.WEBPUSH_VAPID_PRIVATE_KEY)
    public_key = (settings.WEBPUSH_VAPID_PUBLIC_KEY or "").strip()
    claims = {
        "aud": audience,
        "exp": int(time.time()) + 12 * 3600,
        "sub": (settings.WEBPUSH_VAPID_SUBJECT or "").strip(),
    }
    token = jwt.encode(claims, private_key, algorithm="ES256")
    return f"vapid t={token}, k={public_key}"


def send_webpush(endpoint: str, p256dh: str, auth: str, payload: dict, ttl: int = _DEFAULT_TTL):
    """Envía un mensaje Web Push cifrado a `endpoint`."""
    if not is_configured():
        raise WebPushError("Web Push no está configurado.", retryable=False)

    try:
        destination = validate_push_endpoint(endpoint)
    except ValueError:
        raise WebPushError("Endpoint de suscripción inválido.", retryable=False) from None

    plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    body = encrypt_payload(plaintext, p256dh, auth)
    headers = {
        "Authorization": build_vapid_authorization(endpoint),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(ttl),
        "Host": urlparse(destination.url).netloc,
    }
    try:
        with requests.Session() as session:
            session.trust_env = False
            session.mount("https://", PinnedPushAdapter(destination))
            response = session.post(
                destination.url,
                data=body,
                headers=headers,
                timeout=_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
    except requests.RequestException as exc:
        raise WebPushError(
            f"Error de red al enviar Web Push ({type(exc).__name__}).",
            retryable=True,
        ) from None

    if response.status_code in (404, 410):
        raise WebPushError(
            f"Suscripción Web Push expirada ({response.status_code}).",
            retryable=False,
            gone=True,
            status_code=response.status_code,
        )
    if response.status_code >= 300:
        retryable = response.status_code == 429 or response.status_code >= 500
        raise WebPushError(
            f"Servicio Web Push respondió {response.status_code}.",
            retryable=retryable,
            gone=False,
            status_code=response.status_code,
        )
    return response.status_code
