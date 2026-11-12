from .base import *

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
