from .base import *

DEBUG = False

# 'localhost' se queda porque el healthcheck del contenedor hace wget a
# http://localhost:8000/api/v1/health/ y sin él Django responde 400 y docker
# reinicia el servicio en bucle.
ALLOWED_HOSTS = [
    'stg.terracoreapp.co',
    'localhost',
] + config('ALLOWED_HOSTS_EXTRA', cast=Csv(), default='')

CSRF_TRUSTED_ORIGINS = [
    'https://stg.terracoreapp.co',
] + config('CSRF_EXTRA_TRUSTED_ORIGINS', cast=Csv(), default='')

SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r'^api/v1/health/$']
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# stg frontend is served at stg.terracoreapp.co, same origin as the API.
CORS_ALLOWED_ORIGINS = [
    'https://stg.terracoreapp.co',
]
CORS_ALLOW_CREDENTIALS = True

EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'audit': {
            'format': '%(message)s',
        },
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler'},
        'audit_console': {
            'class': 'logging.StreamHandler',
            'formatter': 'audit',
            'level': 'INFO',
        },
    },
    'loggers': {
        'terracore.audit': {
            'handlers': ['audit_console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': True,
        },
    },
}
