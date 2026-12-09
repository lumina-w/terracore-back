"""Authentication of the internal commercial API (LW-STD-IPI section 5).

Two independent checks, both required:

1. The network layer, by `INTERNAL_COMMERCIAL_EDGE`:
   - `private-network` (the shared VPS, LW-STD-IPI ADR-013): the request must
     carry `X-TerraCore-Internal-Hop: 1`, which only the proxy's private server on
     `INTERNAL_SUBNET` sets; every public location clears it, so a request
     through a public hostname cannot carry it.
   - `cloudflare-access`: the edge adds `Cf-Access-Jwt-Assertion` once the
     Lúmina OS service token is accepted; its signature is verified here, so a
     caller that reaches the origin directly cannot skip the edge. Skipped only
     when `CF_ACCESS_AUD` is empty (local and tests); production refuses to
     start that way while the API is enabled.
2. A JWT client assertion signed by Lúmina OS, verified with the public keys
   of `INTERNAL_COMMERCIAL_PUBLIC_KEYS`, with a single-use `jti`.

No session, CSRF token or user credential is accepted on the namespace.
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import jwt
from django.conf import settings
from django.core.cache import cache
from rest_framework.authentication import BaseAuthentication
from rest_framework.request import Request

from commercial.problems import InternalProblem

ALGORITHMS = ["EdDSA", "ES256"]
MAX_LIFETIME_SECONDS = 60
CLOCK_SKEW_SECONDS = 30
JTI_TTL_SECONDS = 120
CF_HEADER = "HTTP_CF_ACCESS_JWT_ASSERTION"
HOP_HEADER = "HTTP_X_TERRACORE_INTERNAL_HOP"


@dataclass(frozen=True)
class ServicePrincipal:
    """The caller of the internal API. Never a user."""

    kid: str
    jti_hash: str
    scopes: frozenset[str] = field(default_factory=frozenset)

    is_authenticated = True


def _unauthenticated(code: str = "unauthenticated") -> InternalProblem:
    return InternalProblem(401, code, "Service authentication failed.")


@lru_cache(maxsize=4)
def _cf_jwks(team_domain: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"https://{team_domain}/cdn-cgi/access/certs", cache_keys=True)


def verify_network_layer(request: Request) -> None:
    if settings.INTERNAL_COMMERCIAL_EDGE == "private-network":
        if request.META.get(HOP_HEADER) != "1":
            raise _unauthenticated()
        return
    verify_cloudflare_access(request)


def verify_cloudflare_access(request: Request) -> None:
    audience = settings.CF_ACCESS_AUD
    if not audience:
        return
    token = request.META.get(CF_HEADER, "")
    if not token:
        raise _unauthenticated()
    team = settings.CF_ACCESS_TEAM_DOMAIN
    try:
        key = _cf_jwks(team).get_signing_key_from_jwt(token).key
        jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=audience,
            issuer=f"https://{team}",
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise _unauthenticated() from exc


def _hash_jti(jti: str) -> str:
    return hmac.new(
        settings.INTERNAL_COMMERCIAL_HASH_KEY.encode(), jti.encode(), hashlib.sha256
    ).hexdigest()


def _bearer(request: Request) -> str:
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthenticated()
    return token.strip()


def claimed_kid(request: Any) -> str:
    """The `kid` a refused assertion claims, unverified, for the access log only.

    Step 4 of the key rotation procedure (standard 15.3) traces any use of a
    retired or compromised key, and those requests are exactly the ones refused
    with `unknown_key`. Never use this value to authorize anything.
    """
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return ""
    try:
        kid = jwt.get_unverified_header(token.strip()).get("kid")
    except jwt.PyJWTError:
        return ""
    if not isinstance(kid, str):
        return ""
    return "".join(c for c in kid if c.isprintable())[:64]


def verify_assertion(token: str) -> ServicePrincipal:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise _unauthenticated() from exc
    kid = header.get("kid")
    keys: dict[str, str] = settings.INTERNAL_COMMERCIAL_PUBLIC_KEYS
    if not isinstance(kid, str) or kid not in keys:
        raise _unauthenticated("unknown_key")
    try:
        claims = jwt.decode(
            token,
            keys[kid],
            algorithms=ALGORITHMS,
            audience=settings.INTERNAL_COMMERCIAL_AUDIENCE,
            issuer=settings.INTERNAL_COMMERCIAL_ISSUER,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "jti", "aud", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise _unauthenticated("token_expired") from exc
    except (jwt.InvalidAudienceError, jwt.InvalidIssuerError) as exc:
        raise _unauthenticated("invalid_audience") from exc
    except jwt.PyJWTError as exc:
        raise _unauthenticated() from exc
    if int(claims["exp"]) - int(claims["iat"]) > MAX_LIFETIME_SECONDS:
        raise _unauthenticated("token_expired")
    jti = str(claims["jti"])
    try:
        fresh = cache.add(f"ipi-jti:{kid}:{_hash_jti(jti)}", 1, JTI_TTL_SECONDS)
    except Exception as exc:  # the replay cache is down: refuse (fail closed)
        raise InternalProblem(503, "unavailable", "Try again later.") from exc
    if not fresh:
        raise _unauthenticated("replayed_token")
    scopes = frozenset(str(claims.get("scope", "")).split())
    return ServicePrincipal(kid=kid, jti_hash=_hash_jti(jti), scopes=scopes)


class ServiceAssertionAuthentication(BaseAuthentication):
    def authenticate(self, request: Request) -> tuple[Any, ServicePrincipal]:
        verify_network_layer(request)
        principal = verify_assertion(_bearer(request))
        return principal, principal

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="internal"'
