from .base import *

CORS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://localhost:3000", "http://localhost:4321"]
CORS_ALLOW_CREDENTIALS = True
ALLOWED_HOSTS = ["*"]

# Print emails (confirmation links, password reset tokens) to the console
# instead of sending real messages through SMTP during local development.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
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
