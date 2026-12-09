import json
import os
from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

from config.cache import default_cache_url

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config("SECRET_KEY")

DEBUG = config("DEBUG", cast=bool)

ALLOWED_HOSTS = config("ALLOWED_HOSTS", cast=Csv())

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "core",
    "accounts",
    "animals",
    "crops",
    "inventory",
    "production",
    "health",
    "dashboard",
    "finance",
    "facilities",
    "billing",
    "notifications",
    "exports",
    "sync",
    "console",
    "commercial",
    "catalog",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "django_apscheduler",
    "django_celery_beat",
    "django_celery_results",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.audit.AuditContextMiddleware",
    "core.middleware.TenantMiddleware",
    "core.middleware.TrialExpiredMiddleware",
    "notifications.middleware.CurrentUserMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME"),
        "USER": config("DB_USER"),
        "PASSWORD": config("DB_PASSWORD"),
        "HOST": config("DB_HOST"),
        "PORT": config("DB_PORT"),
        "OPTIONS": {
            "connect_timeout": 5,
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "es-co"
TIME_ZONE = "America/Bogota"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
MEDIA_URL = "/media/"
MEDIA_ROOT = os.path.join(BASE_DIR, "media")
# Identity documents sent for verification. Never under MEDIA_ROOT, which nginx serves
# publicly: nothing serves this directory (see accounts/verification.py).
PRIVATE_MEDIA_ROOT = os.environ.get("PRIVATE_MEDIA_ROOT", os.path.join(BASE_DIR, "private_media"))
# The avatar endpoint caps photos at 2 MB itself (`accounts/avatar.py`); this keeps any
# other multipart body from being buffered in memory past that.
FILE_UPLOAD_MAX_MEMORY_SIZE = 2_621_440

AUTH_USER_MODEL = "accounts.User"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "notifications.authentication.JWTAuthenticationWithUser",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "core.exception_handler.custom_exception_handler",
    "DEFAULT_PAGINATION_CLASS": "core.pagination.FlexiblePageNumberPagination",
    "PAGE_SIZE": 50,
    # Scoped throttles share counters across workers through the default cache.
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "auth_login": "10/min",
        "auth_register": "10/hour",
        "auth_password_reset": "5/hour",
        "auth_email_confirm": "20/hour",
        "auth_google": "20/hour",
        "auth_logout": "30/min",
        "billing_referral": "20/hour",
        "billing_payment_method": "10/hour",
        "profile_avatar": "20/hour",
        "profile_verification": "10/hour",
        "whatsapp_webhook": "300/min",
        "bulk_import": "20/hour",
        "export": "60/hour",
        "sync": "120/min",
        "bulk_operation": "30/hour",
        "costly_read": "120/min",
        "internal": "120/min",
        "public_catalog": "300/min",
    },
    # Detrás de nginx el REMOTE_ADDR es el del contenedor. Con NUM_PROXIES=1
    # DRF toma la última entrada de X-Forwarded-For, que es la que añade nginx
    # y el cliente no puede falsificar.
    "NUM_PROXIES": 1,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "TerraCore API",
    "DESCRIPTION": "API REST para gestión agroindustrial multitenant.\n\nTodos los endpoints requieren autenticación JWT (Bearer token) salvo `/api/v1/auth/login/` y `/api/v1/auth/refresh/`.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # schema/docs/redoc exponen el mapa completo de la API: solo personal
    # interno (is_staff). Con el default de drf-spectacular (AllowAny) eran
    # públicas, e IsAuthenticated no basta porque el registro es abierto.
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAdminUser"],
    # JWT para clientes de API; sesión para abrir Swagger/ReDoc en el navegador
    # tras iniciar sesión en /lw-console/ por el túnel SSH.
    "SERVE_AUTHENTICATION": [
        "notifications.authentication.JWTAuthenticationWithUser",
        "rest_framework.authentication.SessionAuthentication",
    ],
    # Integration routes between Lúmina W services (/internal/...) are not part
    # of the product API and never appear in the served schema.
    "PREPROCESSING_HOOKS": ["core.openapi.exclude_internal_endpoints"],
    # Swagger UI and ReDoc assets come from drf-spectacular-sidecar through
    # /static/, never from a CDN: the nginx CSP allows only 'self' scripts.
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    "SCHEMA_PATH_PREFIX": "/api/v1",
    "COMPONENT_SPLIT_REQUEST": True,
    "SORT_OPERATIONS": False,
}

from corsheaders.defaults import default_headers  # noqa: E402

CORS_ALLOW_HEADERS = (*default_headers, "x-terracore-auth")

# Refresh token cookie (accounts/cookies.py). Same origin everywhere, so Strict.
REFRESH_COOKIE = {
    "NAME": "tc_refresh",
    "PATH": "/api/v1/auth/",
    "SAMESITE": "Strict",
    "SECURE": config("REFRESH_COOKIE_SECURE", default=True, cast=bool),
}

SIMPLE_JWT = {
    # Sesión deslizante tipo Spotify: el access dura 24 h (también cuando el
    # cliente trabaja sin internet y no puede refrescar) y cada refresh entrega
    # uno nuevo de 180 días (rotación), así que solo pide login quien pasa seis
    # meses sin abrir la app.
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=24),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=180),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

# Logging de los entornos desplegados: production.py y staging.py lo heredan tal
# cual; local.py y test.py lo reemplazan. Todo sale por la salida estándar del
# contenedor, que es lo que muestra `docker compose logs` (ver
# docs/DEPLOYMENT.md § Monitor logs).
#
# - El root tiene el handler `console`, con fecha, nivel y logger en cada línea.
#   Antes no tenía ninguno: en `web` un `logger.error` solo salía por el handler
#   de último recurso de Python (sin fecha ni nivel), y los 500 de
#   `django.request` no salían, porque el logger `django` traía los handlers por
#   defecto de Django (consola solo con DEBUG y correo a ADMINS, que está vacío)
#   y con ellos Python ya no recurre al de último recurso.
# - `billing` y `celery` en INFO de forma explícita, aunque alguien suba el
#   root: eventos de cobro, licencias y cancelaciones, y el marcador
#   `[BILLING_DOUBLE_PAYMENT]` (`billing.services`, nivel error).
# - `django.request` en ERROR: solo los 5xx. Cada 4xx (token vencido, 404 de un
#   escáner) sería una línea más, y el access log de gunicorn ya registra cada
#   request.
# - `terracore.audit` conserva su handler y su formato, sin propagar.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "audit": {
            "format": "%(message)s",
        },
        "console": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
            "datefmt": "%Y-%m-%dT%H:%M:%S%z",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "console",
        },
        "audit_console": {
            "class": "logging.StreamHandler",
            "formatter": "audit",
            "level": "INFO",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "terracore.audit": {
            "handlers": ["audit_console"],
            "level": "INFO",
            "propagate": False,
        },
        "django": {"level": "INFO"},
        "django.request": {"level": "ERROR"},
        "billing": {"level": "INFO"},
        "celery": {"level": "INFO"},
    },
}

# Email configuration
EMAIL_BACKEND = config("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = config("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = config("EMAIL_PORT", cast=int, default=587)
# Sin timeout, un relay SMTP caído deja colgada la petición (p. ej. crear un
# usuario) hasta que gunicorn mata el worker.
EMAIL_TIMEOUT = config("EMAIL_TIMEOUT", cast=int, default=15)
# El timeout de smtplib es por operación (cada dirección del DNS, EHLO, STARTTLS,
# login, envío), no total. La invitación de usuarios se envía dentro de la
# petición del admin, así que usa uno corto para no dejarla esperando a un
# relay que no responde (endurecimiento; no es la causa de errores de acceso).
INVITATION_EMAIL_TIMEOUT = config("INVITATION_EMAIL_TIMEOUT", cast=int, default=5)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", cast=bool, default=True)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="noreply@terracoreapp.co")
FRONTEND_URL = config("FRONTEND_URL", default="http://localhost:5173")

# WhatsApp Business Cloud API (Meta). Todo por entorno; sin `WHATSAPP_ENABLED`,
# el token o el id del número no se envía nada (falla cerrado). Ver
# docs/DEPLOYMENT.md § WhatsApp notifications.
WHATSAPP_ENABLED = config("WHATSAPP_ENABLED", cast=bool, default=False)
WHATSAPP_ACCESS_TOKEN = config("WHATSAPP_ACCESS_TOKEN", default="")
WHATSAPP_PHONE_NUMBER_ID = config("WHATSAPP_PHONE_NUMBER_ID", default="")
WHATSAPP_API_VERSION = config("WHATSAPP_API_VERSION", default="v21.0")
WHATSAPP_TEMPLATE_LANGUAGE = config("WHATSAPP_TEMPLATE_LANGUAGE", default="es")
# Plantilla por defecto y una por categoría (dos variables: {{1}} título, {{2}} detalle).
WHATSAPP_TEMPLATE_DEFAULT = config("WHATSAPP_TEMPLATE_DEFAULT", default="terracore_alerta")
WHATSAPP_TEMPLATES = {
    category: config(f"WHATSAPP_TEMPLATE_{category.upper()}", default=WHATSAPP_TEMPLATE_DEFAULT)
    for category in ("stock", "vaccines", "animal_health", "finance", "billing", "verification")
}
WHATSAPP_WEBHOOK_VERIFY_TOKEN = config("WHATSAPP_WEBHOOK_VERIFY_TOKEN", default="")
WHATSAPP_APP_SECRET = config("WHATSAPP_APP_SECRET", default="")

# Web Push (PWA instalada, RFC 8030 / 8291 / 8292). Sin `WEBPUSH_ENABLED` y las
# llaves VAPID, no se envía nada (falla cerrado).
WEBPUSH_ENABLED = config("WEBPUSH_ENABLED", cast=bool, default=False)
WEBPUSH_ALLOWED_HOSTS = config(
    "WEBPUSH_ALLOWED_HOSTS",
    cast=Csv(),
    default="fcm.googleapis.com,*.push.services.mozilla.com,*.notify.windows.com,web.push.apple.com",
)
WEBPUSH_VAPID_PUBLIC_KEY = config("WEBPUSH_VAPID_PUBLIC_KEY", default="")
WEBPUSH_VAPID_PRIVATE_KEY = config("WEBPUSH_VAPID_PRIVATE_KEY", default="")
WEBPUSH_VAPID_SUBJECT = config("WEBPUSH_VAPID_SUBJECT", default="mailto:noreply@terracoreapp.co")

# Celery
from celery.schedules import crontab  # noqa: E402

CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="redis://localhost:6379/0")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
# Cola única del proyecto. Es el mismo nombre que Celery usa por defecto, ahora
# explícito: beat y cada `.delay`/`.apply_async` sin `queue=` publican aquí, y el
# worker de los compose tiene que consumirla (`-Q celery`). Antes el worker
# leía solo `default` y nada publicaba en ella, así que los cobros, el fin de
# prueba y las cancelaciones programadas se encolaban y no corrían nunca. Ver
# docs/DEPLOYMENT.md § Celery queues y tests/test_celery_queues.py.
CELERY_TASK_DEFAULT_QUEUE = "celery"
# El worker y beat no reemplazan el root logger al arrancar. Con el default
# (True) Celery borra el handler `console` de LOGGING y pone el suyo (stderr,
# otro formato, sin el nombre del logger). Con False lo conserva y solo fija el
# nivel del root al de `-l` (`info` en los compose).
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# Caducidad de cada mensaje que publica beat: 12 horas. Un mensaje que nadie
# consumió a tiempo (worker caído, cola sin consumidor) lo descarta el worker al
# leerlo, en vez de correr después junto a la copia de la noche siguiente: con
# un cobro rechazado, `next_billing_date` sigue vencida y cada copia extra de
# `charge_monthly_subscriptions` volvía a cobrar la tarjeta. 12 horas cubre un
# deploy o una caída de horas, mantiene cada corrida en el mismo día de Bogotá
# (la última sale a las 04:00 y caduca a las 16:00) y, por ser menos de 24,
# deja viva a lo sumo una copia de cada tarea diaria.
# La clave es `expire_seconds`, la de `DatabaseScheduler` (el de los compose):
# la guarda en `PeriodicTask.expire_seconds` y la reescribe en cada arranque
# de beat. `expires`, la de Celery, se descarta al copiar la entrada a la base.
_BEAT_EXPIRE_SECONDS = 12 * 60 * 60
CELERY_BEAT_SCHEDULE = {
    # Internal commercial API for Lúmina OS: yesterday's activity counts and
    # the retention of its tables (commercial/services/activity.py).
    "commercial-snapshot-daily-activity": {
        "task": "commercial.tasks.snapshot_daily_activity",
        "schedule": crontab(hour=0, minute=30),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    "commercial-prune": {
        "task": "commercial.tasks.prune_commercial_data",
        "schedule": crontab(hour=5, minute=0),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    "charge-monthly-subscriptions": {
        "task": "billing.tasks.charge_monthly_subscriptions",
        "schedule": crontab(hour=2, minute=0),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    "check-expired-trials": {
        "task": "billing.tasks.check_expired_trials",
        "schedule": crontab(hour=1, minute=0),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    "apply-scheduled-cancellations": {
        "task": "billing.tasks.apply_scheduled_cancellations",
        "schedule": crontab(hour=3, minute=0),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    # Después de las de billing: un fin de prueba cobrado a la 01:00 ya dejó el
    # tenant en `active` y no recibe el aviso de prueba vencida.
    "check-trial-notifications": {
        "task": "billing.tasks.check_trial_notifications",
        "schedule": crontab(hour=4, minute=0),
        "options": {"expire_seconds": _BEAT_EXPIRE_SECONDS},
    },
    # Consulta en Wompi los cobros que siguen PENDING. Wompi crea toda
    # transacción en PENDING y avisa el resultado por webhook; esta tarea es el
    # otro camino que su documentación pide, para el webhook que no llega (o
    # que llega tarde y la ventana anti-replay rechaza). Cada copia caduca
    # antes de la corrida siguiente: a lo sumo una viva.
    "poll-pending-payments": {
        "task": "billing.tasks.poll_pending_payments",
        "schedule": crontab(minute="*/10"),
        "options": {"expire_seconds": 10 * 60},
    },
}

# Caché compartida, en el Redis de Celery. Guarda los contadores de throttling de
# DRF (REST_FRAMEWORK, arriba) y el de reenvíos de `ResendConfirmationView`. Sin
# CACHES, Django usa una caché en memoria por proceso: cada worker de gunicorn
# contaba por su lado (el límite real era el configurado por el número de
# workers) y cada deploy ponía los contadores en cero.
#
# - LOCATION: `CACHE_URL` si está definida; si no, la URL del broker de Celery
#   con otra base de datos (la 1 mientras broker y resultados usen la 0), así
#   que los servidores no necesitan ninguna variable nueva. Ver config/cache.py.
#   Con un broker que no es Redis y sin `CACHE_URL` queda vacía: production.py
#   y staging.py no arrancan así (`require_shared_cache`).
# - KEY_PREFIX: production.py y staging.py ponen cada uno el suyo.
# - OPTIONS: redis-py no pone timeouts por defecto. Sin ellos, un Redis que no
#   contesta dejaría colgado al worker de gunicorn hasta su timeout (120 s).
#
# Si Redis no responde, un endpoint con `throttle_scope` contesta 500 con el
# contrato de errores (core/exception_handler.py) y la vista no se ejecuta:
# falla cerrado, no deja pasar sin contar. Los endpoints sin `throttle_scope`
# no tocan la caché. test.py usa memoria local siempre, y local.py también
# salvo que se defina `CACHE_URL`.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": config("CACHE_URL", default="")
        or default_cache_url(CELERY_BROKER_URL, CELERY_RESULT_BACKEND),
        "KEY_PREFIX": "terracore",
        "OPTIONS": {
            "socket_connect_timeout": 2,
            "socket_timeout": 2,
            # JSON en vez del pickle por defecto: ver config/cache.py.
            "serializer": "config.cache.JSONCacheSerializer",
        },
    }
}

# Wompi
# Plans a tenant can be moved to (license code at registration or in billing/activate/).
# Production sells only Semilla until the owner opens the others; local, staging and
# tests open all three by default. A tenant already on a plan keeps it.
SELLABLE_PLANS = config("SELLABLE_PLANS", cast=Csv(), default="semilla")

WOMPI_PUBLIC_KEY = config("WOMPI_PUBLIC_KEY", default="")
WOMPI_PRIVATE_KEY = config("WOMPI_PRIVATE_KEY", default="")
WOMPI_EVENTS_SECRET = config("WOMPI_EVENTS_SECRET", default="")
# Secreto de integridad: firma cada transacción que se crea por API (`signature`).
# Es un tercer secreto, distinto de la llave privada y del secreto de eventos.
# Sin él no se envía ningún cobro a Wompi (ver `billing/wompi_service.py`).
WOMPI_INTEGRITY_SECRET = config("WOMPI_INTEGRITY_SECRET", default="")
WOMPI_BASE_URL = config("WOMPI_BASE_URL", default="https://sandbox.wompi.co/v1")
GOOGLE_OAUTH_CLIENT_ID = config("GOOGLE_OAUTH_CLIENT_ID", default="")

# Client IDs cuyos access_token aceptamos en /auth/google/. Un token emitido
# para otra app no vale aquí. Si hay clientes nativos (Android/iOS) con su
# propio client_id, se añaden aquí separados por coma.
GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [
    client_id
    for client_id in config(
        "GOOGLE_OAUTH_ALLOWED_CLIENT_IDS",
        cast=Csv(),
        default=GOOGLE_OAUTH_CLIENT_ID,
    )
    if client_id
]

GOOGLE_OAUTH_CLIENT_SECRET = config("GOOGLE_OAUTH_CLIENT_SECRET", default="")

# Internal commercial API for Lúmina OS (`/internal/commercial/v1/`, LW-STD-IPI).
# Off unless enabled. Callers sign a short JWT with a key listed in
# INTERNAL_COMMERCIAL_PUBLIC_KEYS (JSON object: key id -> PEM public key).
COMMERCIAL_REPORTING_TIMEZONE = "America/Bogota"
INTERNAL_COMMERCIAL_API_ENABLED = config(
    "INTERNAL_COMMERCIAL_API_ENABLED", cast=bool, default=False
)
INTERNAL_COMMERCIAL_PUBLIC_KEYS = json.loads(
    config("INTERNAL_COMMERCIAL_PUBLIC_KEYS", default="{}")
)
INTERNAL_COMMERCIAL_AUDIENCE = config("INTERNAL_COMMERCIAL_AUDIENCE", default="terracore:dev")
INTERNAL_COMMERCIAL_ISSUER = config("INTERNAL_COMMERCIAL_ISSUER", default="lumina-os:dev")
# `private-network`: only the proxy's private server sets X-TerraCore-Internal-Hop
# (ADR-013). `cloudflare-access`: verified against CF_ACCESS_AUD, skipped when it
# is empty (local only).
INTERNAL_COMMERCIAL_EDGE = config("INTERNAL_COMMERCIAL_EDGE", default="private-network")
CF_ACCESS_TEAM_DOMAIN = config("CF_ACCESS_TEAM_DOMAIN", default="")
CF_ACCESS_AUD = config("CF_ACCESS_AUD", default="")
INTERNAL_COMMERCIAL_HASH_KEY = config("INTERNAL_COMMERCIAL_HASH_KEY", default="") or SECRET_KEY

# Product catalog (`catalog` app): public read at /api/v1/public/ for the landing,
# the guide and the app, and /internal/catalog/v1/ for Lúmina OS to edit it, with
# the same service JWT and network check as the commercial API. The values below
# only fill the product record when it is first created; Lúmina OS edits it after.
APP_NAME = config("APP_NAME", default="TerraCore")
SUPPORT_EMAIL = config("SUPPORT_EMAIL", default="contact@luminaw.co")
CATALOG_PRODUCT_SLUG = config(
    "CATALOG_PRODUCT_SLUG", default=INTERNAL_COMMERCIAL_AUDIENCE.split(":", 1)[0]
)
CATALOG_DOCS_URL = config("CATALOG_DOCS_URL", default="https://docs.terracoreapp.co")
INTERNAL_CATALOG_API_ENABLED = config("INTERNAL_CATALOG_API_ENABLED", cast=bool, default=False)
# HTTPS deploy hooks of the static consumers (landing, guide), called once per
# burst of catalog writes so they rebuild with the new copy.
CATALOG_REBUILD_WEBHOOK_URLS = config("CATALOG_REBUILD_WEBHOOK_URLS", cast=Csv(), default="")
CATALOG_REBUILD_DEBOUNCE_SECONDS = 15
