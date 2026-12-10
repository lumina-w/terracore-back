from typing import Any

from celery import shared_task

from commercial.services.activity import prune, snapshot_day


@shared_task
def snapshot_daily_activity() -> str:
    return snapshot_day().date.isoformat()


@shared_task
def prune_commercial_data() -> dict[str, Any]:
    return prune()
