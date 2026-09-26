"""Lógica de `/sync/`: pull paginado y push con las mismas reglas que la API REST.

El push es la puerta trasera de cinco módulos: todo lo que el cliente hizo sin
conexión entra por aquí. Por eso cada registro pasa por lo mismo que pasaría por
su ViewSet: rol, plan, sede permitida, FK acotadas por tenant y los validadores
de campo del serializer REST. Un registro que no cumple no rompe el lote: vuelve
en `rejected` con el motivo y el resto sigue.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from animals.models import Animal
from core.audit import log_action
from core.models import Tenant
from facilities.services import permitted_facility_ids, scope_to_permitted_facilities
from health.models import VaccineRecord
from health.services import discount_vaccine_supply
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch
from production.services import consume_supply_for_batch, get_consumable_supply

from .serializers import (
    AnimalSyncSerializer,
    AnimalSyncWriteSerializer,
    ProductionBatchSyncSerializer,
    ProductionBatchSyncWriteSerializer,
    SupplySyncSerializer,
    SupplySyncWriteSerializer,
    ToolSyncSerializer,
    ToolSyncWriteSerializer,
    VaccineRecordSyncSerializer,
    VaccineRecordSyncWriteSerializer,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = 500

# Mismo corte que `IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly`, que es
# la regla de los cinco ViewSets: admin y operador crean y editan, solo admin
# borra, solo lectura no escribe.
_WRITE_ROLES = frozenset({"admin", "operator"})
_DELETE_ROLES = frozenset({"admin"})

# Mismo corte que `IsProfessionalOrEnterprise` en `ToolViewSet`.
_PROFESSIONAL_PLANS = frozenset({Tenant.Plan.PROFESIONAL, Tenant.Plan.ENTERPRISE})

_FIELD_ERROR_SUMMARY = (
    "Hay errores en los campos enviados. Revisa la información e intenta de nuevo."
)


def _discount_vaccine_stock(ctx, record):
    """Lo mismo que el create REST de vacunas: el insumo aplicado se descuenta al
    crear el registro, con su movimiento de salida. Sin stock, `ValidationError`
    sobre `quantity_used` y el registro tampoco se crea."""
    if record.supply_used_id and record.quantity_used:
        discount_vaccine_supply(ctx.tenant, record.supply_used, record.quantity_used, ctx.user)


def _consume_batch_supplies(ctx, batch):
    """Lo mismo que el create REST de lotes: cada línea de `supplies_used` con
    `supply_id` descuenta del insumo y deja su movimiento "Producción
    registrada". El insumo tiene que estar vivo y en una sede permitida
    (`get_consumable_supply`). Un insumo ausente o sin stock lanza
    `ValidationError`: el savepoint deshace el lote y lo ya descontado."""
    for item in batch.supplies_used or []:
        supply_id = item.get("supply_id") if isinstance(item, dict) else None
        if not supply_id:
            continue
        try:
            supply = get_consumable_supply(ctx.tenant, supply_id, ctx.user)
        except Supply.DoesNotExist:
            raise ValidationError(
                {"supplies_used": [f"El insumo con ID {supply_id} no existe en tu inventario."]}
            ) from None
        quantity = float(item["quantity"])
        if float(supply.quantity) < quantity:
            raise ValidationError(
                {
                    "supplies_used": [
                        f"Stock insuficiente de '{supply.name}': tienes "
                        f"{float(supply.quantity)} {supply.unit} y el lote usa "
                        f"{quantity} {supply.unit}."
                    ]
                }
            )
        consume_supply_for_batch(ctx.tenant, supply, quantity, ctx.user, batch)


def _apply_offline_stock(ctx, supply, record):
    """El cliente sin conexión ajusta el stock mandando la cantidad nueva en un
    update. `SupplySerializer` ignora `quantity` en los updates (el stock solo se
    mueve con movimiento), así que aquí la diferencia se registra como un ajuste
    manual, igual que `adjust-stock`. Sin esto el ajuste offline se perdería."""
    if record.get("quantity") is None:
        return
    try:
        new_quantity = Decimal(str(record["quantity"])).quantize(Decimal("0.01"))
    except InvalidOperation, ValueError:
        raise ValidationError({"quantity": ["Debe ser un número válido."]}) from None
    if new_quantity < 0:
        raise ValidationError({"quantity": ["La cantidad no puede ser negativa."]})

    locked = Supply.objects.select_for_update().get(pk=supply.pk, tenant=ctx.tenant)
    previous = locked.quantity
    delta = new_quantity - previous
    if delta == 0:
        return
    locked.quantity = new_quantity
    locked.save(update_fields=["quantity", "updated_at"])
    StockMovement.objects.create(
        tenant=ctx.tenant,
        supply=locked,
        user=ctx.user,
        tipo=StockMovement.Tipo.ENTRADA if delta > 0 else StockMovement.Tipo.SALIDA,
        cantidad=abs(delta),
        cantidad_anterior=previous,
        cantidad_nueva=new_quantity,
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
        nota="Ajuste registrado sin conexión",
    )
    log_action(ctx.user, "UPDATE", "Supply", locked.pk)


def _record_initial_stock(ctx, supply):
    """Lo mismo que `SupplyViewSet.perform_create`: un insumo que nace con
    existencias deja su entrada de inventario inicial, o el kárdex no cuadra."""
    if supply.quantity > 0:
        StockMovement.objects.create(
            tenant=ctx.tenant,
            supply=supply,
            user=ctx.user,
            tipo=StockMovement.Tipo.ENTRADA,
            cantidad=supply.quantity,
            cantidad_anterior=0,
            cantidad_nueva=supply.quantity,
            reason=StockMovement.StockReason.INVENTARIO_INICIAL,
        )


@dataclass(frozen=True)
class SyncModel:
    key: str
    model: type
    read_serializer: type
    write_serializer: type
    audit_name: str
    duplicate_error: dict
    # Ruta hasta la sede, igual que en `scope_to_permitted_facilities`.
    facility_field: str = "facility"
    allowed_plans: frozenset | None = None
    has_responsible: bool = False
    after_create: Callable | None = None
    # Recibe (ctx, obj, record): lo que el update necesita además del serializer.
    after_update: Callable | None = None


SYNC_MODELS = (
    SyncModel(
        key="animals",
        model=Animal,
        read_serializer=AnimalSyncSerializer,
        write_serializer=AnimalSyncWriteSerializer,
        audit_name="Animal",
        duplicate_error={"code": ["Ya existe un animal con este código en esta finca."]},
    ),
    SyncModel(
        key="supplies",
        model=Supply,
        read_serializer=SupplySyncSerializer,
        write_serializer=SupplySyncWriteSerializer,
        audit_name="Supply",
        duplicate_error={"code": ["Ya existe un insumo con este código."]},
        after_create=_record_initial_stock,
        after_update=_apply_offline_stock,
    ),
    SyncModel(
        key="tools",
        model=Tool,
        read_serializer=ToolSyncSerializer,
        write_serializer=ToolSyncWriteSerializer,
        audit_name="Tool",
        duplicate_error={"code": ["Ya existe una herramienta con este código."]},
        allowed_plans=_PROFESSIONAL_PLANS,
    ),
    SyncModel(
        key="production_batches",
        model=ProductionBatch,
        read_serializer=ProductionBatchSyncSerializer,
        write_serializer=ProductionBatchSyncWriteSerializer,
        audit_name="ProductionBatch",
        duplicate_error={"batch_code": ["Ya existe un lote con este código."]},
        has_responsible=True,
        after_create=_consume_batch_supplies,
    ),
    SyncModel(
        key="vaccine_records",
        model=VaccineRecord,
        read_serializer=VaccineRecordSyncSerializer,
        write_serializer=VaccineRecordSyncWriteSerializer,
        audit_name="VaccineRecord",
        duplicate_error={"code": ["Ya existe un registro con este código."]},
        # La vacuna no guarda sede: la hereda del animal.
        facility_field="animal__facility",
        has_responsible=True,
        after_create=_discount_vaccine_stock,
    ),
)

SYNC_KEYS = tuple(spec.key for spec in SYNC_MODELS)


# ── Pull ─────────────────────────────────────────────────────────────────────


def parse_sync_timestamp(raw):
    """Cualquier ISO 8601: con offset (`+00:00`, que es lo que emite
    `server_timestamp`), con `Z` o sin zona (se toma como UTC). Un `+` que llegó
    sin codificar en la query string se lee como espacio: se reintenta con él.
    Devuelve None si no es una fecha."""
    if not raw:
        return None
    value = str(raw).strip()
    for candidate in (value, value.replace(" ", "+")):
        try:
            parsed = parse_datetime(candidate)
        except ValueError:
            parsed = None
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = parsed.replace(tzinfo=UTC)
            return parsed
    return None


def encode_cursor(obj):
    """Posición estable en el orden `(updated_at, pk)`: el timestamp solo no
    basta, porque varias filas pueden compartirlo y las que quedan al otro lado
    del corte de página se perderían."""
    stamp = obj.updated_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{stamp}|{obj.pk}"


def decode_cursor(raw):
    stamp_raw, sep, pk_raw = str(raw).rpartition("|")
    stamp = parse_sync_timestamp(stamp_raw) if sep else None
    try:
        pk = uuid.UUID(pk_raw)
    except ValueError:
        pk = None
    if stamp is None or pk is None:
        raise ValidationError({"detail": "El cursor de sincronización no es válido."})
    return stamp, pk


def _requested_specs(raw_models):
    if not raw_models:
        return SYNC_MODELS
    wanted = {name.strip() for name in str(raw_models).split(",")}
    return tuple(spec for spec in SYNC_MODELS if spec.key in wanted)


def build_pull(tenant, user, params):
    """Filas cambiadas desde `last_sync`, a lo sumo `PAGE_SIZE` por modelo.

    Cuando un modelo tiene más, la respuesta lleva `<key>_has_more` y
    `<key>_cursor`; el cliente repite el pull con `<key>_cursor` (y `models`
    para no volver a pedir los modelos ya completos) hasta agotarlos.
    """
    last_sync = parse_sync_timestamp(params.get("last_sync"))
    payload = {"server_timestamp": timezone.now().isoformat()}

    for spec in _requested_specs(params.get("models")):
        qs = spec.model.objects.filter(tenant=tenant)
        qs = scope_to_permitted_facilities(qs, user, field=spec.facility_field)
        if last_sync:
            qs = qs.filter(updated_at__gt=last_sync)
        raw_cursor = params.get(f"{spec.key}_cursor")
        if raw_cursor:
            stamp, pk = decode_cursor(raw_cursor)
            qs = qs.filter(Q(updated_at__gt=stamp) | Q(updated_at=stamp, pk__gt=pk))

        rows = list(qs.order_by("updated_at", "pk")[: PAGE_SIZE + 1])
        page = rows[:PAGE_SIZE]
        payload[spec.key] = spec.read_serializer(page, many=True).data
        if len(rows) > PAGE_SIZE:
            payload[f"{spec.key}_has_more"] = True
            payload[f"{spec.key}_cursor"] = encode_cursor(page[-1])

    return payload


# ── Push ─────────────────────────────────────────────────────────────────────


@dataclass
class _Ctx:
    request: object
    tenant: object
    user: object
    role: str | None
    permitted: set | None


@dataclass
class _Outcome:
    accepted: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    rejected: list = field(default_factory=list)


@dataclass
class _Rejection:
    detail: str
    errors: dict | None = None


def _plain_errors(errors):
    """`serializer.errors` trae ErrorDetail y, en listas anidadas, dicts: todo a
    tipos JSON planos para que el cliente no dependa de cómo los renderiza DRF."""
    if isinstance(errors, dict):
        return {str(k): _plain_errors(v) for k, v in errors.items()}
    if isinstance(errors, list):
        return [_plain_errors(v) for v in errors]
    return str(errors)


def _validation_rejection(errors):
    errors = _plain_errors(errors)
    if not isinstance(errors, dict):
        errors = {"non_field_errors": errors if isinstance(errors, list) else [errors]}
    top = errors.pop("non_field_errors", None)
    detail = " ".join(top) if isinstance(top, list) and top else _FIELD_ERROR_SUMMARY
    return _Rejection(detail, errors or None)


def _parse_version(raw):
    if isinstance(raw, bool):
        return 1
    try:
        return int(raw)
    except TypeError, ValueError:
        return 1


def _same_id(a, b):
    return str(a or "").strip().lower() == str(b or "").strip().lower()


def _write_rejection(ctx, spec):
    if ctx.role not in _WRITE_ROLES:
        return _Rejection("Tu rol no te permite crear ni editar registros.")
    if spec.allowed_plans is not None and ctx.tenant.plan not in spec.allowed_plans:
        return _Rejection("Este módulo no está disponible en tu plan.")
    return None


def _delete_rejection(ctx, spec):
    if ctx.role not in _DELETE_ROLES:
        return _Rejection("Solo un administrador puede eliminar registros.")
    if spec.allowed_plans is not None and ctx.tenant.plan not in spec.allowed_plans:
        return _Rejection("Este módulo no está disponible en tu plan.")
    return None


def _in_scope(ctx, spec, instance):
    if ctx.permitted is None:
        return True
    qs = scope_to_permitted_facilities(
        spec.model.objects.filter(pk=instance.pk), ctx.user, field=spec.facility_field
    )
    return qs.exists()


def _facility_rejection(ctx, spec, validated, instance):
    """Una sede asignada tiene que ser una de las permitidas. Sin sede se admite,
    igual que en REST: el registro queda en el consolidado."""
    if ctx.permitted is None:
        return None
    if spec.facility_field == "animal__facility":
        animal = validated.get("animal", getattr(instance, "animal", None))
        facility_id = getattr(animal, "facility_id", None)
        field_name, message = "animal", "No tienes acceso a la sede de este animal."
    else:
        facility = validated.get("facility", getattr(instance, "facility", None))
        facility_id = getattr(facility, "pk", None)
        field_name, message = "facility", "No tienes acceso a esta sede."
    if facility_id is not None and facility_id not in ctx.permitted:
        return _Rejection(message, {field_name: [message]})
    return None


def _save(ctx, spec, serializer, record_id, *, created, record=None, **kwargs):
    """Guarda en un savepoint: un código duplicado, o un descuento de stock que
    no alcanza, rechaza este registro sin tumbar la transacción ni el resto del
    lote, y deshace lo que ya se hubiera escrito de él."""
    try:
        with transaction.atomic():
            obj = serializer.save(**kwargs)
            if created and spec.after_create:
                spec.after_create(ctx, obj)
            elif not created and spec.after_update:
                spec.after_update(ctx, obj, record or {})
    except IntegrityError:
        logger.exception("Sync push: duplicate %s %s", spec.key, record_id)
        return None, _Rejection(_FIELD_ERROR_SUMMARY, spec.duplicate_error)
    except ValidationError as exc:
        logger.exception("Sync push: %s %s refused while saving", spec.key, record_id)
        return None, _validation_rejection(exc.detail)
    return obj, None


def _create(ctx, spec, record, record_id):
    rejection = _write_rejection(ctx, spec)
    if rejection:
        return rejection
    serializer = spec.write_serializer(data=record, context={"request": ctx.request})
    if not serializer.is_valid():
        return _validation_rejection(serializer.errors)
    rejection = _facility_rejection(ctx, spec, serializer.validated_data, None)
    if rejection:
        return rejection

    kwargs = {"tenant": ctx.tenant, "id": record_id}
    if spec.has_responsible and ctx.role != "admin":
        # Como en REST: quien no es admin queda como responsable de lo que crea.
        kwargs["responsible"] = ctx.user
    obj, rejection = _save(ctx, spec, serializer, record_id, created=True, **kwargs)
    if rejection:
        return rejection
    log_action(ctx.user, "CREATE", spec.audit_name, obj.pk)
    return None


def _update(ctx, spec, record, instance, record_id):
    if (
        spec.has_responsible
        and ctx.role != "admin"
        and "responsible" in record
        and not _same_id(record.get("responsible"), instance.responsible_id)
    ):
        # REST corta si el campo viene; aquí solo si cambia, porque el outbox
        # reenvía el registro entero y el valor que ya tenía no es un cambio.
        return _Rejection("Solo Admin puede cambiar el responsable.")
    serializer = spec.write_serializer(
        instance, data=record, partial=True, context={"request": ctx.request}
    )
    if not serializer.is_valid():
        return _validation_rejection(serializer.errors)
    rejection = _facility_rejection(ctx, spec, serializer.validated_data, instance)
    if rejection:
        return rejection
    _, rejection = _save(
        ctx,
        spec,
        serializer,
        record_id,
        created=False,
        record=record,
        version=instance.version + 1,
    )
    return rejection


def _apply_record(ctx, spec, record, record_id, outcome):
    """Aplica un registro y deja el resultado en `outcome`."""

    def reject(rejection, instance=None):
        entry = {
            "model": spec.key,
            "id": str(record_id),
            "detail": rejection.detail,
            # La copia del servidor, para que el cliente deshaga su cambio local.
            "record": spec.read_serializer(instance).data if instance is not None else None,
        }
        if rejection.errors:
            entry["errors"] = rejection.errors
        outcome.rejected.append(entry)
        logger.warning("Sync push rejected %s %s: %s", spec.key, record_id, rejection.detail)

    client_version = _parse_version(record.get("version", 1))
    client_deleted = bool(record.get("deleted_at"))

    instance = (
        spec.model.objects.select_for_update().filter(tenant=ctx.tenant, pk=record_id).first()
    )

    if instance is None:
        if spec.model.objects.filter(pk=record_id).exists():
            # El id existe en otro tenant: no se crea ni se dice de quién es.
            reject(_Rejection("No se pudo guardar este registro."))
            return
        if client_deleted:
            # Creado y borrado sin conexión: no hay nada que crear.
            outcome.accepted.append(str(record_id))
            return
        rejection = _create(ctx, spec, record, record_id)
        if rejection:
            reject(rejection)
        else:
            outcome.accepted.append(str(record_id))
        return

    if not _in_scope(ctx, spec, instance):
        reject(_Rejection("No tienes acceso a la sede de este registro."))
        return

    if client_deleted:
        if instance.deleted_at is not None:
            outcome.accepted.append(str(record_id))
            return
        rejection = _delete_rejection(ctx, spec)
        if rejection:
            reject(rejection, instance)
            return
        if client_version < instance.version:
            outcome.conflicts.append(spec.read_serializer(instance).data)
            return
        instance.soft_delete()
        log_action(ctx.user, "DELETE", spec.audit_name, instance.pk)
        outcome.accepted.append(str(record_id))
        return

    rejection = _write_rejection(ctx, spec)
    if rejection:
        reject(rejection, instance)
        return
    if instance.deleted_at is not None or client_version < instance.version:
        # El servidor gana: el cliente recibe la copia vigente (borrada o no).
        outcome.conflicts.append(spec.read_serializer(instance).data)
        return

    rejection = _update(ctx, spec, record, instance, record_id)
    if rejection:
        instance.refresh_from_db()
        reject(rejection, instance)
    else:
        outcome.accepted.append(str(record_id))


def apply_push(request, tenant, data):
    """Aplica el outbox del cliente: `{<key>: [registros]}`.

    Responde `accepted` (ids guardados), `conflicts` (copias del servidor cuando
    su versión es más nueva) y `rejected` (`{model, id, detail, errors?,
    record}` por cada registro que no pasó rol, plan, sede o validación).
    Un registro que falla por un error inesperado no aparece en ninguna lista:
    el cliente lo conserva y lo reintenta.
    """
    if not isinstance(data, dict):
        raise ValidationError({"detail": "El cuerpo debe ser un objeto con una lista por modelo."})

    user = request.user
    ctx = _Ctx(
        request=request,
        tenant=tenant,
        user=user,
        role=getattr(user, "role", None),
        permitted=permitted_facility_ids(user),
    )
    outcome = _Outcome()
    server_timestamp = timezone.now().isoformat()

    for spec in SYNC_MODELS:
        records = data.get(spec.key, [])
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, dict) or not record.get("id"):
                continue
            raw_id = record.get("id")
            try:
                record_id = uuid.UUID(str(raw_id))
            except ValueError:
                logger.exception("Sync push: invalid id for %s: %r", spec.key, raw_id)
                outcome.rejected.append(
                    {
                        "model": spec.key,
                        "id": str(raw_id),
                        "detail": "El id del registro no es válido.",
                        "record": None,
                    }
                )
                continue
            try:
                with transaction.atomic():
                    _apply_record(ctx, spec, record, record_id, outcome)
            except Exception:
                logger.exception("Sync push error for %s %s", spec.key, record_id)

    return {
        "server_timestamp": server_timestamp,
        "conflicts": outcome.conflicts,
        "accepted": outcome.accepted,
        "rejected": outcome.rejected,
    }
