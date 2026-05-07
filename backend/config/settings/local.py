from .base import *

CORS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://localhost:3000", "http://localhost:4321"]
CORS_ALLOW_CREDENTIALS = True
ALLOWED_HOSTS = ['*']
LOGGING = {
    'version': 1,
    'handlers': {
        'console': {'class': 'logging.StreamHandler'},
    },
    'root': {
        'handlers': ['console'],
        'level': 'ERROR',
    },
}
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
