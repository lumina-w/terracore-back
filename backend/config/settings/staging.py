from .base import *

DEBUG = False
ALLOWED_HOSTS = ['staging.terracore.app']

SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# CORS para testing con frontend en staging
CORS_ALLOWED_ORIGINS = [
    'https://staging.terracore.app',
    'http://localhost:5173',  # Vite dev para testing local
]

# DB: base de datos staging (copia de prod, sin datos reales de clientes)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': config('DB_NAME', default='terracore_staging'),
        'USER': config('DB_USER'),
        'PASSWORD': config('DB_PASSWORD'),
        'HOST': config('DB_HOST'),
        'PORT': config('DB_PORT'),
    }
}

LOGGING = {
    # ... igual que production pero con nivel DEBUG para ver más
}
