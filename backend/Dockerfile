# syntax=docker/dockerfile:1
# terracore-back image: one image for web, scheduler, celery and celery-beat.
# Stages (container dependencies standard, engineering-standards):
#   deps     production dependencies from the hashed lockfile, nothing else
#   dev      deps plus tooling and tests (dev.txt); local compose and CI tests
#   build    deps plus the source and collected static files
#   runtime  what staging and production run; the default target
# Dependencies install only here, when the image is built. A source change
# reuses the dependency layers; only a lockfile change reinstalls them.

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements/base.txt requirements/base.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps -r requirements/base.txt

FROM deps AS dev
COPY requirements/dev.txt requirements/dev.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    /opt/venv/bin/pip install --require-hashes --no-deps -r requirements/dev.txt
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
# The checkout is bind-mounted over /app (local compose) or /workspace (CI);
# this copy only makes the image usable on its own.
COPY . .
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

FROM deps AS build
COPY . .
# collectstatic runs at build time with dummy vars: no real secrets needed
# because this API has no admin and no frontend; output goes to /build/staticfiles.
RUN SECRET_KEY=collectstatic-build-dummy \
    DEBUG=False \
    ALLOWED_HOSTS=localhost \
    DB_NAME=x \
    DB_USER=x \
    DB_PASSWORD=x \
    DB_HOST=localhost \
    DB_PORT=5432 \
    DJANGO_SETTINGS_MODULE=config.settings.production \
    /opt/venv/bin/python manage.py collectstatic --noinput

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime
# wget backs the compose healthchecks.
RUN apt-get update && apt-get install -y --no-install-recommends wget && rm -rf /var/lib/apt/lists/*
RUN groupadd -r -g 10001 app && useradd -r -u 10001 -g app -d /app -s /usr/sbin/nologin app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --from=build --chown=app:app /build /app

# media_data and private_media mount here. A named volume created empty inherits whatever
# ownership exists at this path in the image at that moment, not whatever
# process happens to write into it first, so this has to exist (and be
# owned by app) before the volume is ever created, not fixed after the fact.
RUN mkdir -p /app/logs /app/media /app/private_media && touch /app/logs/audit.log \
    && chown -R app:app /app/logs /app/media /app/private_media
USER app

# GUNICORN_WORKERS is read from .env via docker-compose's env_file; falls
# back to 3 when unset. Worker class stays the sync default.
CMD gunicorn config.wsgi:application \
    --bind 0.0.0.0:8000 \
    --workers ${GUNICORN_WORKERS:-3} \
    --timeout 120 \
    --log-level info \
    --access-logfile -
