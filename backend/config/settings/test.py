from config.settings.base import *  # noqa: F401, F403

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

# Los tests nunca deben conectarse a Redis ni heredar credenciales locales de
# WhatsApp desde `.env`.
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
WHATSAPP_ENABLED = False
WHATSAPP_ACCESS_TOKEN = ""
WHATSAPP_PHONE_NUMBER_ID = ""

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

SELLABLE_PLANS = ["semilla", "profesional", "enterprise"]
