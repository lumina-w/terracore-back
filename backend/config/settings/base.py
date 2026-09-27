import os
from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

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
    "drf_spectacular",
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
    # ScopedRateThrottle solo actúa donde la vista declara throttle_scope, así
    # que esto no toca los endpoints de negocio: cubre los públicos, que son
    # los únicos que un atacante puede martillar sin credenciales.
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "auth_login": "10/min",
        "auth_register": "10/hour",
        "auth_password_reset": "5/hour",
        "auth_email_confirm": "20/hour",
        "auth_google": "20/hour",
        "auth_logout": "30/min",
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
    "SCHEMA_PATH_PREFIX": "/api/v1",
    "COMPONENT_SPLIT_REQUEST": True,
    "SORT_OPERATIONS": False,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "audit": {
            "format": "%(message)s",
        },
    },
    "handlers": {
        "audit_console": {
            "class": "logging.StreamHandler",
            "formatter": "audit",
            "level": "INFO",
        },
    },
    "loggers": {
        "terracore.audit": {
            "handlers": ["audit_console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# Email configuration
EMAIL_BACKEND = config("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = config("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = config("EMAIL_PORT", cast=int, default=587)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", cast=bool, default=True)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="noreply@terracoreapp.co")
FRONTEND_URL = config("FRONTEND_URL", default="http://localhost:5173")

# Celery
from celery.schedules import crontab  # noqa: E402

CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="redis://localhost:6379/0")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_BEAT_SCHEDULE = {
    "charge-monthly-subscriptions": {
        "task": "billing.tasks.charge_monthly_subscriptions",
        "schedule": crontab(hour=2, minute=0),
    },
    "check-expired-trials": {
        "task": "billing.tasks.check_expired_trials",
        "schedule": crontab(hour=1, minute=0),
    },
    "apply-scheduled-cancellations": {
        "task": "billing.tasks.apply_scheduled_cancellations",
        "schedule": crontab(hour=3, minute=0),
    },
}

# Wompi
WOMPI_PUBLIC_KEY = config("WOMPI_PUBLIC_KEY", default="")
WOMPI_PRIVATE_KEY = config("WOMPI_PRIVATE_KEY", default="")
WOMPI_EVENTS_SECRET = config("WOMPI_EVENTS_SECRET", default="")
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
