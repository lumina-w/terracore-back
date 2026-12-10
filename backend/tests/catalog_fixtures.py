"""Signed Lúmina OS requests for the catalog tests (imported by each test module)."""

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from rest_framework.test import APIClient

AUDIENCE = "terracore:dev"
ISSUER = "lumina-os:dev"
ALL_CATALOG_SCOPES = "catalog:read catalog:write"
PUBLIC_BASE = "/api/v1/public"
INTERNAL_BASE = "/internal/catalog/v1"


def _public_pem(key: Ed25519PrivateKey) -> str:
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


@pytest.fixture
def catalog_signing_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


@pytest.fixture
def internal_catalog_api(settings, catalog_signing_key):
    settings.INTERNAL_CATALOG_API_ENABLED = True
    settings.INTERNAL_COMMERCIAL_PUBLIC_KEYS = {"k1": _public_pem(catalog_signing_key)}
    settings.INTERNAL_COMMERCIAL_AUDIENCE = AUDIENCE
    settings.INTERNAL_COMMERCIAL_ISSUER = ISSUER
    settings.INTERNAL_COMMERCIAL_EDGE = "cloudflare-access"
    settings.CF_ACCESS_AUD = ""
    return settings


@pytest.fixture
def make_catalog_token(catalog_signing_key):
    def make(**overrides):
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "scope": ALL_CATALOG_SCOPES,
            "iat": now,
            "exp": now + 60,
            "jti": str(uuid.uuid4()),
        }
        key = overrides.pop("_key", None) or catalog_signing_key
        kid = overrides.pop("_kid", None) or "k1"
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": kid})

    return make


@pytest.fixture
def internal_client(internal_catalog_api, make_catalog_token):
    """Make an authenticated request to /internal/catalog/v1/* with a fresh JWT."""

    def call(method: str, path: str, data=None, token=None, headers=None, **params):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token or make_catalog_token()}")
        extra = headers or {}
        fn = getattr(client, method.lower())
        url = f"{INTERNAL_BASE}{path}"
        if method.upper() in ("GET", "HEAD", "DELETE"):
            return fn(url, params, **extra)
        return fn(url, data=data, format="json", **extra)

    return call
