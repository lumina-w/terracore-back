from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from typing import Iterable

from core.audit import log_action
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from animals.models import Animal
from animals.serializers import AnimalSerializer
from health.models import VaccineRecord
from health.serializers import VaccineRecordSerializer
from inventory.models import Supply, Tool
from inventory.serializers import SupplySerializer, ToolSerializer
from production.models import ProductionBatch
from production.serializers import ProductionBatchSerializer


PULL_MAX = 500

# table_name -> (Model, Serializer, min_role_for_write)
MODEL_REGISTRY: dict[str, tuple[type, type, str]] = {
    "animals":            (Animal,          AnimalSerializer,           "operator"),
    "supplies":           (Supply,          SupplySerializer,           "operator"),
    "tools":              (Tool,            ToolSerializer,             "operator"),
    "production_batches": (ProductionBatch, ProductionBatchSerializer,  "operator"),
    "vaccine_records":    (VaccineRecord,   VaccineRecordSerializer,    "operator"),
}


def _role_allows(role: str, operation: str) -> bool:
    if role == "admin":
        return True
    if role == "operator":
        return operation in ("INSERT", "UPDATE")
    return False


def _serialize(instance, serializer_cls) -> dict:
    return serializer_cls(instance).data


def _operation_for(instance) -> str:
    if instance.deleted_at is not None:
        return "DELETE"
    return "INSERT" if instance.version == 1 else "UPDATE"


def apply_changes(tenant, user, changes: list[dict]) -> tuple[list[dict], list[dict]]:
    """Aplica los cambios push del cliente.

    Devuelve (applied, conflicts). Aborta con PermissionDenied si algún cambio
    apunta a una fila de otro tenant.
    """
    applied: list[dict] = []
    conflicts: list[dict] = []
    role = getattr(user, "role", None)

    with transaction.atomic():
        for change in changes:
            table = change["table"]
            operation = change["operation"]
            obj_id = change["id"]
            payload = change.get("payload") or {}
            client_updated_at = change["client_updated_at"]

            if table not in MODEL_REGISTRY:
                conflicts.append({
                    "table": table, "id": obj_id, "reason": "unknown_table",
                    "server_version": None,
                })
                continue

            Model, Serializer, _ = MODEL_REGISTRY[table]

            if not _role_allows(role, operation):
                conflicts.append({
                    "table": table, "id": obj_id, "reason": "forbidden_role",
                    "server_version": None,
                })
                continue

            existing = Model.objects.filter(pk=obj_id).first()
            if existing is not None and existing.tenant_id != tenant.id:
                raise PermissionDenied(
                    "El cambio apunta a un registro de otro tenant."
                )

            sid = transaction.savepoint()
            try:
                if operation == "DELETE":
                    if existing is None or existing.deleted_at is not None:
                        transaction.savepoint_commit(sid)
                        continue
                    existing.deleted_at = timezone.now()
                    existing.save()
                    log_action(user, "SYNC_DELETE", Model.__name__, existing.pk)
                    applied.append({
                        "table": table, "id": str(existing.pk),
                        "operation": "DELETE",
                        "version": existing.version,
                        "server_updated_at": existing.updated_at.isoformat(),
                    })
                    transaction.savepoint_commit(sid)
                    continue

                # INSERT / UPDATE
                if existing is None:
                    payload_full = {**payload, "id": str(obj_id)}
                    serializer = Serializer(data=payload_full)
                    if not serializer.is_valid():
                        conflicts.append({
                            "table": table, "id": obj_id,
                            "reason": f"invalid_payload:{serializer.errors}",
                            "server_version": None,
                        })
                        transaction.savepoint_rollback(sid)
                        continue
                    instance = Model(id=obj_id, tenant=tenant)
                    for k, v in serializer.validated_data.items():
                        setattr(instance, k, v)
                    instance.save(_skip_version_bump=True)
                    log_action(user, "SYNC_INSERT", Model.__name__, instance.pk)
                    applied.append({
                        "table": table, "id": str(instance.pk),
                        "operation": "INSERT",
                        "version": instance.version,
                        "server_updated_at": instance.updated_at.isoformat(),
                    })
                    transaction.savepoint_commit(sid)
                    continue

                # UPDATE existing
                if client_updated_at < existing.updated_at:
                    conflicts.append({
                        "table": table, "id": obj_id,
                        "reason": "server_wins_timestamp",
                        "server_version": existing.version,
                    })
                    transaction.savepoint_rollback(sid)
                    continue

                serializer = Serializer(existing, data=payload, partial=True)
                if not serializer.is_valid():
                    conflicts.append({
                        "table": table, "id": obj_id,
                        "reason": f"invalid_payload:{serializer.errors}",
                        "server_version": existing.version,
                    })
                    transaction.savepoint_rollback(sid)
                    continue
                instance = serializer.save()
                log_action(user, "SYNC_UPDATE", Model.__name__, instance.pk)
                applied.append({
                    "table": table, "id": str(instance.pk),
                    "operation": "UPDATE",
                    "version": instance.version,
                    "server_updated_at": instance.updated_at.isoformat(),
                })
                transaction.savepoint_commit(sid)

            except PermissionDenied:
                raise
            except Exception as exc:  # noqa: BLE001
                transaction.savepoint_rollback(sid)
                conflicts.append({
                    "table": table, "id": obj_id,
                    "reason": f"exception:{exc.__class__.__name__}",
                    "server_version": existing.version if existing else None,
                })

    return applied, conflicts


def pull_changes(tenant, since: datetime | None) -> tuple[list[dict], bool, datetime | None]:
    """Devuelve cambios del servidor posteriores a `since` (UTC).

    Incluye soft-deleted como operation=DELETE. Limitado a PULL_MAX rows en total.
    """
    if since is None:
        since = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)

    server_changes: list[dict] = []
    has_more = False
    cursor: datetime | None = None

    for table, (Model, Serializer, _) in MODEL_REGISTRY.items():
        remaining = PULL_MAX - len(server_changes)
        if remaining <= 0:
            has_more = True
            break
        qs = (
            Model.objects.for_tenant(tenant)
            .filter(updated_at__gt=since)
            .order_by("updated_at", "id")
        )
        rows = list(qs[: remaining + 1])
        if len(rows) > remaining:
            has_more = True
            rows = rows[:remaining]
        for instance in rows:
            payload = _serialize(instance, Serializer)
            server_changes.append({
                "table": table,
                "operation": _operation_for(instance),
                "id": str(instance.pk),
                "payload": payload,
                "server_updated_at": instance.updated_at,
                "version": instance.version,
            })
            if cursor is None or instance.updated_at > cursor:
                cursor = instance.updated_at

    return server_changes, has_more, cursor


def sync(tenant, user, last_sync_at: datetime | None, changes: list[dict]) -> dict:
    applied, conflicts = apply_changes(tenant, user, changes)
    server_changes, has_more, next_cursor = pull_changes(tenant, last_sync_at)
    return {
        "applied": applied,
        "conflicts": conflicts,
        "server_changes": server_changes,
        "synced_at": timezone.now(),
        "has_more": has_more,
        "next_cursor": next_cursor,
    }
