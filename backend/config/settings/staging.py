from config.cache import require_shared_cache
from config.settings.base import *

DEBUG = False

# 'localhost' se queda porque el healthcheck del contenedor hace wget a
# http://localhost:8000/api/v1/health/ y sin él Django responde 400 y docker
# reinicia el servicio en bucle.
ALLOWED_HOSTS = [
    "stg.terracoreapp.co",
    "localhost",
] + config("ALLOWED_HOSTS_EXTRA", cast=Csv(), default="")

CSRF_TRUSTED_ORIGINS = [
    "https://stg.terracoreapp.co",
] + config("CSRF_EXTRA_TRUSTED_ORIGINS", cast=Csv(), default="")

SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^api/v1/health/$"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# stg frontend is served at stg.terracoreapp.co, same origin as the API.
CORS_ALLOWED_ORIGINS = [
    "https://stg.terracoreapp.co",
]
CORS_ALLOW_CREDENTIALS = True

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"

# Prefijo de las claves de la caché (contadores de throttling), propio de cada
# entorno. Producción y staging tienen cada uno su Redis; si algún día
# comparten uno, sus contadores siguen sin mezclarse.
require_shared_cache(CACHES)
CACHES = {"default": {**CACHES["default"], "KEY_PREFIX": "terracore-stg"}}

# LOGGING es el de base.py: consola a stdout, que sale en `docker compose logs`.

SELLABLE_PLANS = config("SELLABLE_PLANS", cast=Csv(), default="semilla,profesional,enterprise")
