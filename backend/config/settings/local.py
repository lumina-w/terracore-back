from config.settings.base import *

CORS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://localhost:3000", "http://localhost:4321"]
CORS_ALLOW_CREDENTIALS = True
ALLOWED_HOSTS = ["*"]

# Print emails (confirmation links, password reset tokens) to the console
# instead of sending real messages through SMTP during local development.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Without `CACHE_URL` the cache is this process's memory: `runserver` is a single
# process, so the throttle counters are exact and logging in does not need a
# running Redis. Set `CACHE_URL` in `.env` to use that Redis instead, like the
# deployed environments do (CACHES in base.py).
if not config("CACHE_URL", default=""):
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Local dev VAPID defaults so Web Push can be tested on localhost without manual .env setup.
WEBPUSH_ENABLED = config("WEBPUSH_ENABLED", cast=bool, default=True)
WEBPUSH_VAPID_PUBLIC_KEY = config(
    "WEBPUSH_VAPID_PUBLIC_KEY",
    default="BM1r5pT9yW1v7Z4jP8kQ2xN6mR3sL0vB9cF4dG8hJ1kL5mN2pQ6rS9tU3vW7xY0zA2bC4dE6fG8hI0jK2lM4nO6",
)
if not config("WEBPUSH_VAPID_PUBLIC_KEY", default="") or not config(
    "WEBPUSH_VAPID_PRIVATE_KEY", default=""
):
    import base64 as _b64

    from cryptography.hazmat.primitives import serialization as _ser
    from cryptography.hazmat.primitives.asymmetric import ec as _ec

    # Deterministic P-256 keypair for local development only (derived from fixed scalar = 42).
    _dev_priv = _ec.derive_private_key(42, _ec.SECP256R1())
    _dev_pub_bytes = _dev_priv.public_key().public_bytes(
        encoding=_ser.Encoding.X962,
        format=_ser.PublicFormat.UncompressedPoint,
    )
    WEBPUSH_VAPID_PUBLIC_KEY = _b64.urlsafe_b64encode(_dev_pub_bytes).rstrip(b"=").decode("ascii")
    WEBPUSH_VAPID_PRIVATE_KEY = (
        _b64.urlsafe_b64encode((42).to_bytes(32, "big")).rstrip(b"=").decode("ascii")
    )

LOGGING = {
    "version": 1,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
    },
    "root": {
        "handlers": ["console"],
        "level": "ERROR",
    },
}

SELLABLE_PLANS = config("SELLABLE_PLANS", cast=Csv(), default="semilla,profesional,enterprise")

# The Vite dev server runs on plain http://localhost.
REFRESH_COOKIE = {**REFRESH_COOKIE, "SECURE": False}  # noqa: F405
