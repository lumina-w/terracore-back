"""Debounced rebuild webhook notifications for static consumers (mikairo-back ADR 0016)."""

import logging
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger(__name__)

DEBOUNCE_CACHE_KEY = "catalog:rebuild:scheduled"
WEBHOOK_TIMEOUT_SECONDS = 10


def schedule_catalog_rebuild() -> None:
    """Queue a debounced Celery task to notify configured static site deploy hooks."""
    urls: list[str] = getattr(settings, "CATALOG_REBUILD_WEBHOOK_URLS", [])
    if not urls:
        return

    def _enqueue() -> None:
        debounce_seconds: int = getattr(settings, "CATALOG_REBUILD_DEBOUNCE_SECONDS", 15)
        try:
            acquired = cache.add(DEBOUNCE_CACHE_KEY, "1", timeout=max(debounce_seconds, 1))
        except Exception:
            logger.warning("catalog rebuild debounce cache unavailable; enqueueing immediately")
            acquired = True
        if not acquired:
            return
        from catalog.tasks import trigger_catalog_rebuild

        trigger_catalog_rebuild.apply_async(countdown=debounce_seconds)

    transaction.on_commit(_enqueue)


def fire_rebuild_webhooks() -> dict[str, int]:
    """POST each configured HTTPS deploy hook URL. Returns counts of ok and failed calls."""
    urls: list[str] = getattr(settings, "CATALOG_REBUILD_WEBHOOK_URLS", [])
    ok = 0
    failed = 0
    for raw_url in urls:
        url = raw_url.strip()
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            logger.warning("skipping non-https catalog rebuild webhook")
            failed += 1
            continue
        try:
            response = requests.post(url, timeout=WEBHOOK_TIMEOUT_SECONDS)
            if 200 <= response.status_code < 300:
                ok += 1
            else:
                logger.warning(
                    "catalog rebuild webhook returned %s",
                    response.status_code,
                    extra={"host": parsed.netloc},
                )
                failed += 1
        except requests.RequestException:
            logger.exception("catalog rebuild webhook failed", extra={"host": parsed.netloc})
            failed += 1
    return {"ok": ok, "failed": failed}
