"""Read queries of the internal commercial API, in the contract's shapes.

The only cross-tenant reads of TerraCore. They return allowlisted dicts built
by `commercial.snapshots`, never model instances.
"""

import base64
import binascii
import json
import re
import uuid
from datetime import date, datetime
from typing import Any

from django.db.models import QuerySet
from django.utils.dateparse import parse_datetime

from billing.models import Payment
from commercial.models import ActivityDaily, CommercialEvent, CommercialTombstone
from commercial.problems import InternalProblem
from commercial.services.outbox import committed_watermark
from commercial.snapshots import (
    ACTIVE,
    DELETED,
    PAYMENT_STATUS,
    SUBSCRIPTION_STATUS,
    SUSPENDED,
    account_snapshot,
    iso,
    payment_snapshot,
    subscription_snapshot,
)
from core.models import Tenant

MAX_ACTIVITY_DAYS = 92
Page = tuple[list[dict[str, Any]], str | None, bool]


def _invalid(code: str, detail: str) -> InternalProblem:
    return InternalProblem(400, code, detail)


def _encode(values: list[str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


def _decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, binascii.Error) as exc:
        raise _invalid("invalid_cursor", "Unreadable cursor.") from exc
    if not (
        isinstance(values, list) and len(values) == 2 and all(isinstance(v, str) for v in values)
    ):
        raise _invalid("invalid_cursor", "Unreadable cursor.")
    moment = parse_aware_datetime(values[0])
    try:
        after_id = uuid.UUID(values[1])
    except ValueError:
        moment = None
    if moment is None:
        raise _invalid("invalid_cursor", "Unreadable cursor.")
    return moment, after_id


def parse_aware_datetime(raw: str) -> datetime | None:
    """An RFC 3339 instant with its offset; None for anything else."""
    try:
        value = parse_datetime(raw)
    except ValueError:
        return None
    if value is None or value.tzinfo is None:
        return None
    return value


def _account_uuid(raw: str | None) -> uuid.UUID | None:
    if raw is None:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise _invalid("invalid_parameter", "Unknown `account_id`.") from exc


def _paginate(
    rows: QuerySet, *, limit: int, cursor: str | None, updated_since: datetime | None
) -> tuple[list[Any], str | None, bool]:
    """Rows ordered by (updated_at, id), keyset paginated."""
    if updated_since is not None:
        rows = rows.filter(updated_at__gte=updated_since)
    if cursor:
        moment, after_id = _decode(cursor)
        rows = rows.filter(updated_at__gte=moment).exclude(updated_at=moment, id__lte=after_id)
    page = list(rows.order_by("updated_at", "id")[: limit + 1])
    has_more = len(page) > limit
    page = page[:limit]
    next_cursor = _encode([page[-1].updated_at.isoformat(), str(page[-1].pk)]) if page else None
    return page, next_cursor, has_more


def tombstone_snapshot(tombstone: CommercialTombstone) -> dict[str, Any]:
    erased = iso(tombstone.erased_at)
    return {
        "id": str(tombstone.account_id),
        "account_type": "organization",
        "status": DELETED,
        "created_at": iso(tombstone.account_created_at) or erased,
        "updated_at": erased,
        "deleted_at": erased,
        "erased": True,
        "country": None,
        "members_count": 0,
        "current_plan_code": None,
        "current_subscription_status": "canceled",
        "acquisition": None,
        "contact": None,
        "display_name": None,
    }


def account_detail(account_id: str) -> dict[str, Any] | None:
    try:
        pk = uuid.UUID(account_id)
    except ValueError:
        return None
    tenant = Tenant.objects.filter(pk=pk, erased_at__isnull=True).first()
    if tenant is not None:
        return account_snapshot(tenant)
    tombstone = CommercialTombstone.objects.filter(account_id=pk).first()
    return tombstone_snapshot(tombstone) if tombstone else None


def account_page(
    *,
    limit: int,
    cursor: str | None,
    updated_since: datetime | None,
    status: str | None,
    include_deleted: bool,
) -> Page:
    """Live tenants. Erased ones (deleted, or kept only for their payments) come only via
    detail and events."""
    tenants = Tenant.objects.filter(erased_at__isnull=True)
    if status == ACTIVE:
        tenants = tenants.filter(active=True)
    elif status == SUSPENDED:
        tenants = tenants.filter(active=False)
    elif status == DELETED:
        tenants = tenants.none()
    rows, next_cursor, has_more = _paginate(
        tenants, limit=limit, cursor=cursor, updated_since=updated_since
    )
    return [account_snapshot(t) for t in rows], next_cursor, has_more


def subscription_page(
    *,
    limit: int,
    cursor: str | None,
    updated_since: datetime | None,
    status: str | None,
    account_id: str | None,
) -> Page:
    tenants = Tenant.objects.all()
    if status is not None:
        codes = [code for code, name in SUBSCRIPTION_STATUS.items() if name == status]
        tenants = tenants.filter(billing_status__in=codes)
    pk = _account_uuid(account_id)
    if pk is not None:
        tenants = tenants.filter(pk=pk)
    rows, next_cursor, has_more = _paginate(
        tenants, limit=limit, cursor=cursor, updated_since=updated_since
    )
    return [subscription_snapshot(t) for t in rows], next_cursor, has_more


def payment_page(
    *,
    limit: int,
    cursor: str | None,
    updated_since: datetime | None,
    status: str | None,
    account_id: str | None,
) -> Page:
    payments = Payment.objects.all()
    if status is not None:
        codes = [code for code, name in PAYMENT_STATUS.items() if name == status]
        payments = payments.filter(status__in=codes)
    pk = _account_uuid(account_id)
    if pk is not None:
        payments = payments.filter(tenant_id=pk)
    rows, next_cursor, has_more = _paginate(
        payments, limit=limit, cursor=cursor, updated_since=updated_since
    )
    return [payment_snapshot(p) for p in rows], next_cursor, has_more


def event_dict(event: CommercialEvent) -> dict[str, Any]:
    return {
        "event_id": str(event.id),
        "sequence": str(event.sequence),
        "type": event.type,
        "occurred_at": iso(event.occurred_at),
        "account_id": str(event.account_id),
        "subject_id": event.subject_id or None,
        "data": event.data,
    }


def event_page(
    *, limit: int, after: str | None, types: list[str] | None
) -> tuple[list[dict[str, Any]], str, bool]:
    """Events after the cursor and up to the committed watermark (IPI-DATA-04a).

    A cursor is always the sequence of an event the API returned, so if that
    event no longer exists it was pruned: the consumer must reconcile (410).
    """
    start = 0
    if after:
        if not re.fullmatch(r"[0-9]{1,18}", after):
            raise _invalid("invalid_cursor", "The cursor is a sequence number.")
        start = int(after)
        if start and not CommercialEvent.objects.filter(sequence=start).exists():
            raise InternalProblem(410, "cursor_expired", "Run a full reconciliation.")
    events = CommercialEvent.objects.filter(sequence__gt=start, sequence__lte=committed_watermark())
    if types:
        events = events.filter(type__in=types)
    rows = list(events.order_by("sequence")[: limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = str(rows[-1].sequence) if rows else str(start)
    return [event_dict(e) for e in rows], next_cursor, has_more


def activity_rows(start: date, end: date) -> list[dict[str, Any]]:
    if end < start:
        raise _invalid("invalid_parameter", "`to` is before `from`.")
    if (end - start).days + 1 > MAX_ACTIVITY_DAYS:
        raise _invalid("range_too_large", f"At most {MAX_ACTIVITY_DAYS} days.")
    return [
        {
            "date": row.date.isoformat(),
            "registered_users": row.registered_users,
            "new_users": row.new_users,
            "active_users_1d": row.active_users_1d,
            "active_users_7d": row.active_users_7d,
            "active_users_30d": row.active_users_30d,
            "active_accounts_30d": row.active_accounts_30d,
            "features": row.features,
        }
        for row in ActivityDaily.objects.filter(date__gte=start, date__lte=end)
    ]
