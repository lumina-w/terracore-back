from .base import *

DEBUG = False

ALLOWED_HOSTS = ['app.terracoreapp.co', 'terracoreapp.co', '2.24.66.223', 'localhost', '127.0.0.1']

CSRF_TRUSTED_ORIGINS = [
    'https://app.terracoreapp.co',
    'https://terracoreapp.co',
]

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

# Frontend is served at app.terracoreapp.co alongside the API (same origin).
# CORS is only required for cross-origin callers (e.g. landing page at terracoreapp.co).
CORS_ALLOWED_ORIGINS = [
    'https://app.terracoreapp.co',
    'https://terracoreapp.co',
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
