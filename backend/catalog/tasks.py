"""Celery tasks for the product catalog app (mikairo-back ADR 0016)."""

from celery import shared_task

from catalog.services.rebuild import fire_rebuild_webhooks


@shared_task(name="catalog.tasks.trigger_catalog_rebuild")
def trigger_catalog_rebuild() -> dict[str, int]:
    """Trigger configured static-site rebuild webhooks after catalog mutations."""
    return fire_rebuild_webhooks()
