from .base import *  # noqa: F401, F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

REST_FRAMEWORK = {
    **REST_FRAMEWORK,
    "DEFAULT_PAGINATION_CLASS": None,
    "PAGE_SIZE": None,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": True,
    "handlers": {},
    "loggers": {},
}

SESSION_ENGINE = "django.contrib.sessions.backends.db"

# Los tests no necesitan Redis: caché en la memoria del proceso, aunque el
# entorno traiga `CACHE_URL`. conftest.py la vacía antes y después de cada test.
# ci.py la hereda.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

MIDDLEWARE = MIDDLEWARE + [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

# Valores falsos de Wompi. Un cobro falla cerrado sin llave privada y sin secreto
# de integridad (`billing.wompi_service.ensure_can_charge`), así que los tests
# de cobro los necesitan. Ningún test habla con Wompi: `conftest.py` cierra la
# red de `billing.wompi_service`.
WOMPI_PRIVATE_KEY = "prv_test_fake"
WOMPI_INTEGRITY_SECRET = "test_integrity_fake"
