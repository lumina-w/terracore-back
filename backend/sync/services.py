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
from core import plan_limits
from core.audit import log_action
from core.models import Tenant
from crops.models import Crop
from crops.services import reconcile_code
from facilities.models import Facility, Location
from facilities.services import (
    FACILITY_REQUIRED_CODE,
    FACILITY_REQUIRED_MSG,
    drop_facility_permissions,
    permitted_facility_ids,
    scope_to_permitted_facilities,
)
from finance.models import Expense, LossRecord, Payment, Purchase, Sale, Supplier, Worker, WorkLog
from health.models import VaccineRecord
from health.services import apply_health_event, return_vaccine_supply, undo_health_event
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance
from inventory.services import refresh_tool_summary
from notifications.activity import activity_batch, current_batch
from production.models import BatchMovement, ProductionBatch
from production.services import (
    BatchInsufficientSuppliesError,
    apply_batch_void,
    consume_supply_for_batch,
    ensure_batch_quantity_fits,
    ensure_movement_deletable,
    get_consumable_supply,
    group_insufficient_supplies,
    refresh_batch_status,
    return_batch_supplies,
    settle_batch_supplies,
)
from sync.serializers import (
    AnimalSyncSerializer,
    AnimalSyncWriteSerializer,
    BatchMovementSyncSerializer,
    BatchMovementSyncWriteSerializer,
    CropSyncSerializer,
    CropSyncWriteSerializer,
    ExpenseSyncSerializer,
    ExpenseSyncWriteSerializer,
    FacilitySyncSerializer,
    FacilitySyncWriteSerializer,
    LocationSyncSerializer,
    LocationSyncWriteSerializer,
    LossRecordSyncSerializer,
    LossRecordSyncWriteSerializer,
    PaymentSyncSerializer,
    PaymentSyncWriteSerializer,
    ProductionBatchSyncSerializer,
    ProductionBatchSyncWriteSerializer,
    PurchaseSyncSerializer,
    PurchaseSyncWriteSerializer,
    SaleSyncSerializer,
    SaleSyncWriteSerializer,
    SupplierSyncSerializer,
    SupplierSyncWriteSerializer,
    SupplySyncSerializer,
    SupplySyncWriteSerializer,
    ToolMaintenanceSyncSerializer,
    ToolMaintenanceSyncWriteSerializer,
    ToolSyncSerializer,
    ToolSyncWriteSerializer,
    VaccineRecordSyncSerializer,
    VaccineRecordSyncWriteSerializer,
    WorkerSyncSerializer,
    WorkerSyncWriteSerializer,
    WorkLogSyncSerializer,
    WorkLogSyncWriteSerializer,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = 500

# Mismo corte que `IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly`, que es
# la regla de los cinco ViewSets: admin y operador crean y editan, solo admin
# borra, solo lectura no escribe.
_WRITE_ROLES = frozenset({"admin", "operator"})
_DELETE_ROLES = frozenset({"admin"})
# Sedes: `IsAdminRole | IsSafeMethodOnly` en `FacilityViewSet`, solo admin escribe.
_ADMIN_ONLY = frozenset({"admin"})

# Mismo corte que `IsProfessionalOrEnterprise` en `ToolViewSet`, `SupplierViewSet`,
# `PurchaseViewSet` y `LossRecordViewSet`.
_PROFESSIONAL_PLANS = frozenset({Tenant.Plan.PROFESIONAL, Tenant.Plan.ENTERPRISE})

_FIELD_ERROR_SUMMARY = (
    "Hay errores en los campos enviados. Revisa la información e intenta de nuevo."
)


# Aviso del push cuando la dosis de una vacunación no se descontó por falta de
# stock. El registro se acepta igual; el cliente lo muestra con este `code`.
DOSE_NOT_DISCOUNTED_CODE = "dose_not_discounted"


def _plain_quantity(value):
    """Una cantidad como la lee una persona: `1.0` es "1" y `0.125`, "0.125"."""
    return format(Decimal(str(value)).normalize(), "f")


def _discount_vaccine_stock(ctx, record):
    """Lo mismo que el create REST de vacunas: el insumo aplicado se descuenta al
    crear el registro, con su movimiento de salida. Sin stock, `ValidationError`
    sobre `quantity_used` y el registro tampoco se crea. Also the product dose,
    the next-dose link and a status change (`apply_health_event`)."""
    _, dose = apply_health_event(ctx.tenant, record, ctx.user)
    if dose and dose.get("reason") == "insufficient_stock":
        event = "El tratamiento" if record.event_type == "tratamiento" else "La vacunación"
        ctx.warnings.append(
            {
                "model": "vaccine_records",
                "id": str(record.pk),
                "code": DOSE_NOT_DISCOUNTED_CODE,
                "detail": (
                    f"{event} se registró, pero la dosis no se descontó de "
                    f"'{dose['supply_name']}': tienes {_plain_quantity(dose['available'])} "
                    f"{dose['unit']} y la dosis usa "
                    f"{_plain_quantity(dose['requested'])} {dose['unit']}. Ajusta el stock en Insumos."
                ),
                "dose_decreased": dose,
            }
        )


def _drop_facility_permissions(ctx, facility):
    """Lo mismo que el DELETE REST de sedes (`delete_facility`): los accesos por
    usuario de la sede se retiran en la misma transacción que el borrado."""
    drop_facility_permissions(facility)


def _return_vaccine_stock(ctx, record):
    """Lo mismo que el DELETE REST de vacunas (`delete_vaccine_record`): lo que
    la creación descontó vuelve a cada insumo, con su movimiento de entrada, en
    la misma transacción que el borrado. `return_vaccine_stock` decide qué se
    devuelve: el descuento explícito (`quantity_used` de `supply_used`) y el de
    la dosis (`dose_quantity_used` de `dose_supply`); nada de lo que el registro
    no descontó, ni a un insumo ya borrado. Como por REST, sube `version` y
    `updated_at` del insumo.

    `_apply_record` la llama con el registro bloqueado y todavía vivo: un
    segundo borrado del mismo registro lo encuentra ya borrado y se acepta sin
    devolver otra vez."""
    return_vaccine_supply(ctx.tenant, record, ctx.user)
    undo_health_event(ctx.tenant, record, ctx.user)


def _consume_batch_supplies(ctx, batch):
    """Lo mismo que el create REST de lotes: cada línea de `supplies_used` con
    `supply_id` descuenta del insumo y deja su movimiento "Producción
    registrada". El insumo tiene que estar vivo y en una sede permitida
    (`get_consumable_supply`). Un insumo ausente lanza `ValidationError`
    apenas se resuelve la línea; el stock se valida agrupado por insumo
    (`group_insufficient_supplies`, la suma de sus líneas, no cada una por
    separado) antes de descontar nada. Sin stock, `ValidationError` con la
    forma del Caso 3 (`detail` + `insufficient_supplies`): el savepoint
    deshace el lote y lo ya descontado.

    Un lote creado y anulado sin conexión llega ya con `voided_at`: no consume
    nada (lo habría devuelto en el mismo instante) y queda `anulado`."""
    if batch.voided_at is not None:
        if ctx.role != "admin":
            raise ValidationError({"detail": ["Solo Admin puede anular un lote."]})
        batch.void_reason = (batch.void_reason or "").strip()
        batch.status = ProductionBatch.Status.ANULADO
        batch.save(update_fields=["void_reason", "status", "updated_at"])
        return
    supply_items = []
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
        supply_items.append((supply, Decimal(str(item["quantity"]))))

    if supply_items:
        insufficient = group_insufficient_supplies(supply_items)
        if insufficient:
            raise BatchInsufficientSuppliesError(insufficient)

    for supply, quantity in supply_items:
        consume_supply_for_batch(ctx.tenant, supply, quantity, ctx.user, batch)


def _settle_batch_supplies(ctx, batch, validated):
    """Lo mismo que el PUT/PATCH REST de lotes (`update_batch`): lo que cambia
    en `supplies_used` se descuenta o se devuelve, insumo por insumo, en el
    mismo savepoint que el guardado. Sin stock para lo que se pide de más, o con
    un insumo que no se puede descontar, `ValidationError`: el registro vuelve
    en `rejected` y ni el lote ni el stock cambian.

    `batch` es la fila que `_apply_record` bloqueó, todavía con lo guardado: la
    diferencia se calcula contra eso y no contra lo que el cliente creía que
    había. Un push reenviado no mueve nada: o llega con la `version` de antes y
    es un conflicto, que no pasa por aquí, o lo guardado ya es lo que trae y la
    diferencia es cero. Un update sin `supplies_used` no toca el stock."""
    voiding = bool(validated.get("voided_at"))
    if batch.voided_at is not None:
        raise ValidationError({"detail": ["El lote está anulado: ya no se puede editar."]})
    if voiding:
        # Same as REST `POST .../void/`: admin only, and everything else the
        # queued copy carries stays as stored (its lines are kept for
        # traceability and give their stock back here, not by difference).
        if ctx.role != "admin":
            raise ValidationError({"detail": ["Solo Admin puede anular un lote."]})
        apply_batch_void(
            ctx.tenant,
            ctx.user,
            batch,
            validated.get("void_reason", ""),
            voided_at=validated["voided_at"],
        )
        for name in list(validated):
            validated.pop(name)
        return
    validated.pop("voided_at", None)
    validated.pop("void_reason", None)
    if "quantity" in validated:
        ensure_batch_quantity_fits(batch, validated["quantity"])
    if "supplies_used" in validated:
        settle_batch_supplies(
            ctx.tenant, ctx.user, batch, batch.supplies_used, validated["supplies_used"]
        )


def _return_batch_supplies(ctx, batch):
    """Lo mismo que el DELETE REST de lotes (`delete_batch`): lo que el lote
    tenía descontado vuelve a cada insumo, con su movimiento de entrada, en la
    misma transacción que el borrado.

    `_apply_record` la llama con el lote bloqueado y todavía vivo: un segundo
    borrado del mismo lote lo encuentra ya borrado y se acepta sin devolver
    otra vez, y uno con `version` vieja es un conflicto que no llega aquí. Un
    lote anulado ya devolvió sus insumos."""
    if batch.voided_at is None:
        return_batch_supplies(ctx.tenant, batch, ctx.user)


def _rename_location_everywhere(ctx, location, validated):
    """Renaming or moving a place offline renames or moves its records, as REST does."""
    from facilities.services import apply_location_change

    apply_location_change(location, validated.get("name"), validated.get("facility"))


def _check_batch_movement(ctx, movement):
    """The same rules as `record_batch_movement` for an exit or an adjustment
    pushed offline: the batch is not voided, an exit fits in what is left and an
    adjustment does not leave it below zero. Then the batch status follows."""
    from finance.ledger import available_quantity
    from production.services import refresh_batch_status

    batch = ProductionBatch.objects.select_for_update().get(pk=movement.batch_id)
    if batch.voided_at is not None or batch.deleted_at is not None:
        raise ValidationError({"detail": ["El lote está anulado o eliminado: no admite salidas."]})
    if available_quantity(batch) < 0:
        raise ValidationError(
            {"quantity": [f"La salida supera lo que queda del lote {batch.batch_code}."]}
        )
    refresh_batch_status(batch)


def _refresh_movement_batch(ctx, movement):
    """The same rule as the REST delete (`delete_batch_movement`): a positive
    adjustment whose units were already used cannot be deleted."""
    from production.services import refresh_batch_status

    batch = ProductionBatch.objects.select_for_update().filter(pk=movement.batch_id).first()
    if batch is not None and batch.deleted_at is None:
        ensure_movement_deletable(batch, movement)
        # The movement row is still live here: the status follows once it is gone.
        transaction.on_commit(lambda: refresh_batch_status(batch))


def _stock_decimal(record, name):
    try:
        value = Decimal(str(record[name])).quantize(Decimal("0.001"))
    except InvalidOperation, ValueError:
        raise ValidationError({name: ["Debe ser un número válido."]}) from None
    if not value.is_finite():
        raise ValidationError({name: ["Debe ser un número válido."]})
    return value


def _adjustment_id(record):
    raw = record.get("adjustment_id")
    if raw in (None, ""):
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        raise ValidationError({"adjustment_id": ["No es un identificador válido."]}) from None


def _apply_offline_stock(ctx, supply, record):
    """El cliente sin conexión ajusta el stock mandando la cantidad nueva en un
    update. `SupplySerializer` ignora `quantity` en los updates (el stock solo se
    mueve con movimiento), así que aquí el cambio se registra como un ajuste
    manual, igual que `adjust-stock`. Sin esto el ajuste offline se perdería.

    Con `quantity_base` (la cantidad que el cliente conocía antes de su primer
    ajuste sin conexión) se aplica la diferencia real, `quantity -
    quantity_base`, sobre el stock que el servidor tiene ahora: si otro
    dispositivo movió el stock mientras tanto, los dos ajustes se suman en vez
    de pisarse. `adjustment_id` es el id del StockMovement que deja el ajuste:
    si ese movimiento ya existe, el push es un reintento de uno ya aplicado y
    no se vuelve a sumar.

    Sin `quantity_base` (clientes anteriores) `quantity` es absoluta y el
    ajuste es `quantity - stock actual`. Una absoluta calculada sobre una copia
    que el servidor movió después (`_outdated_absolute_stock`) no llega aquí:
    `_apply_record` la quita del registro antes de guardar. La del alta
    reenviada de un insumo (`_repeats_opening_stock`) tampoco mueve nada.
    """
    if record.get("quantity") is None:
        return
    new_quantity = _stock_decimal(record, "quantity")
    if new_quantity < 0:
        raise ValidationError({"quantity": ["La cantidad no puede ser negativa."]})
    relative = record.get("quantity_base") is not None
    base = _stock_decimal(record, "quantity_base") if relative else None
    movement_id = _adjustment_id(record) if relative else None

    locked = Supply.objects.select_for_update().get(pk=supply.pk, tenant=ctx.tenant)
    previous = locked.quantity
    if relative:
        if new_quantity == base:
            return
        if movement_id is not None:
            applied = StockMovement.objects.filter(pk=movement_id).first()
            if applied is not None:
                if applied.tenant_id == ctx.tenant.pk and applied.supply_id == locked.pk:
                    logger.info("Sync push: stock adjustment %s already applied", movement_id)
                    return
                raise ValidationError({"adjustment_id": ["No es un identificador válido."]})
        target = previous + (new_quantity - base)
        if target < 0:
            raise ValidationError(
                {"quantity": [f"Stock insuficiente. Disponible: {float(previous)}."]}
            )
    else:
        if _repeats_opening_stock(ctx, locked, record, new_quantity):
            logger.info("Sync push: supply %s creation re-sent, stock untouched", locked.pk)
            return
        target = new_quantity

    delta = target - previous
    if delta == 0:
        return
    locked.quantity = target
    locked.save(update_fields=["quantity", "updated_at"])
    movement = {"id": movement_id} if movement_id is not None else {}
    StockMovement.objects.create(
        **movement,
        tenant=ctx.tenant,
        supply=locked,
        user=ctx.user,
        tipo=StockMovement.Tipo.ENTRADA if delta > 0 else StockMovement.Tipo.SALIDA,
        cantidad=abs(delta),
        cantidad_anterior=previous,
        cantidad_nueva=target,
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
        nota="Ajuste registrado sin conexión",
        # Igual que `adjust-stock`: una entrada es stock pagado, una salida no.
        unit_cost=locked.unit_cost if delta > 0 else None,
    )
    log_action(ctx.user, "UPDATE", "Supply", locked.pk)


def _repeats_opening_stock(ctx, supply, record, quantity):
    """Si una `quantity` absoluta es la del alta del insumo, reenviada, y no un
    ajuste.

    Cuando la respuesta de un push se pierde, el cliente lo reenvía entero. El
    alta de un insumo creado sin conexión llega entonces por segunda vez: el id
    ya existe, entra como update y trae la cantidad con que nació, sin
    `quantity_base` (el alta no lo lleva) ni `updated_at`. Aplicada como
    absoluta devolvía el stock a ese valor: deshacía, con un "Ajuste manual" con
    costo, lo que un lote o una vacuna del primer intento ya habían descontado.

    La cantidad con que nació el insumo es la de su movimiento "Inventario
    inicial", que solo se escribe al crearlo. Si la que llega es esa misma, el
    registro no trae ningún ajuste y el stock no se toca. Con un `updated_at`
    utilizable decide `_outdated_absolute_stock`, como antes: es la copia de un
    cliente anterior, que sí vio los movimientos.
    """
    if parse_sync_timestamp(record.get("updated_at")) is not None:
        return False
    return StockMovement.objects.filter(
        tenant=ctx.tenant,
        supply=supply,
        reason=StockMovement.StockReason.INVENTARIO_INICIAL,
        cantidad=quantity,
    ).exists()


def _apply_stale_stock(ctx, supply, record):
    """Un update con versión vieja pierde sus campos contra el servidor, pero un
    ajuste relativo (`quantity_base`) no choca con nada: se suma al stock
    vigente. Uno absoluto sí pisaría lo que otro dispositivo ya ajustó, así que
    ese se sigue descartando con el conflicto."""
    if record.get("quantity_base") is None:
        return
    _apply_offline_stock(ctx, supply, record)


def _outdated_absolute_stock(supply, record):
    """Los campos de un update de insumo que pierden contra el servidor aunque
    la `version` coincida: la `quantity` absoluta (sin `quantity_base`, de un
    cliente anterior) calculada sobre una copia que el servidor ya movió.

    El consumo (un lote o una vacuna que descuentan el insumo al crearse) y el
    ajuste relativo que el push aplica sobre una `version` vieja mueven el
    stock y `updated_at` sin subir `version`. Aplicar esa cantidad absoluta
    desharía ese movimiento con un "Ajuste manual". Por eso, si el registro
    trae el `updated_at` de su copia y el del servidor es más reciente,
    `quantity` no se aplica: el resto del update sí, y el cliente recibe la
    copia del servidor en `conflicts`.

    Sin `updated_at`, o con uno que no es una fecha, no hay con qué comparar y
    se conserva el comportamiento de siempre: la absoluta se aplica.
    """
    if record.get("quantity") is None or record.get("quantity_base") is not None:
        return ()
    seen = parse_sync_timestamp(record.get("updated_at"))
    if seen is None or supply.updated_at <= seen:
        return ()
    return ("quantity",)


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
            unit_cost=supply.unit_cost,
        )


def _facility_limit_rejection(ctx):
    """Lo mismo que `FacilityViewSet.create`: el tope de sedes del plan. El
    rechazo lleva el cuerpo del 400 REST (`code: plan_limit_reached`,
    `resource`, `limit`, `next_plan`, ...) como `errors`, y `code` también al
    nivel de la entrada para que el cliente abra el modal de mejora."""
    body = plan_limits.limit_reached_body(ctx.tenant, plan_limits.RESOURCE_FACILITIES)
    if body is None:
        return None
    extra = {key: value for key, value in body.items() if key != "detail"}
    return _Rejection(body["detail"], extra, code=body["code"])


def _reconcile_crop_code(ctx, validated):
    """Dos dispositivos que crean cultivos offline eligen el mismo código: el
    servidor asigna el siguiente libre en vez de rechazar el alta. Devuelve
    `{campo: (enviado, final)}`; `_create` guarda el final y se lo informa al
    cliente en `reconciled`."""
    sent = validated.get("code")
    if not sent:
        return {}
    final = reconcile_code(ctx.tenant, sent)
    return {} if final == sent else {"code": (sent, final)}


@dataclass(frozen=True)
class SyncModel:
    key: str
    model: type
    read_serializer: type
    write_serializer: type
    audit_name: str
    duplicate_error: dict
    # Ruta hasta la sede, igual que en `scope_to_permitted_facilities`. `None`
    # si el modelo no tiene sede (`Supplier`) o su REST no la recorta (`Facility`:
    # `GET /facilities/` lista todas las del tenant a cualquier rol).
    facility_field: str | None = "facility"
    write_roles: frozenset = _WRITE_ROLES
    delete_roles: frozenset = _DELETE_ROLES
    write_denied_detail: str = "Tu rol no te permite crear ni editar registros."
    # Campo que guarda al autor (`created_by`, `recorded_by`): lo fija el servidor
    # al crear, siempre, igual que el `perform_create` REST.
    creator_field: str | None = None
    # `prefetch_related` del pull, para los modelos con hijos anidados.
    prefetch: tuple = ()
    # Recibe (ctx) antes de validar un alta y devuelve un `_Rejection` o None.
    create_guard: Callable | None = None
    # Recibe (ctx, validated_data) en un alta y devuelve `{campo: (enviado,
    # final)}` de lo que el servidor reasigna en vez de rechazar.
    reconcile_create: Callable | None = None
    allowed_plans: frozenset | None = None
    has_responsible: bool = False
    after_create: Callable | None = None
    # Recibe (ctx, instance, validated_data) dentro del savepoint del update y
    # antes de guardar, con la fila bloqueada y todavía con lo guardado: lo que
    # el update mueve fuera de la fila según lo que cambia en ella.
    before_update: Callable | None = None
    # Recibe (ctx, obj, record): lo que el update necesita además del serializer.
    after_update: Callable | None = None
    # Recibe (ctx, instance, record): lo que un update con versión vieja todavía
    # aplica aunque sus campos pierdan contra el servidor.
    stale_update: Callable | None = None
    # Recibe (instance, record) antes de guardar un update con versión vigente
    # y devuelve los campos que aun así pierden contra el servidor: no se
    # aplican y el registro vuelve en `conflicts` con la copia del servidor.
    outdated_fields: Callable | None = None
    # Recibe (ctx, instance): lo que el borrado deshace además de marcar la
    # fila, en la misma transacción, con la fila bloqueada y todavía viva.
    after_delete: Callable | None = None


SYNC_MODELS = (
    # El orden es el del push: lo que otros registros referencian va antes (una
    # sede, un cultivo, un proveedor creados en el mismo outbox que lo que los usa).
    SyncModel(
        key="facilities",
        model=Facility,
        read_serializer=FacilitySyncSerializer,
        write_serializer=FacilitySyncWriteSerializer,
        audit_name="Facility",
        duplicate_error={"name": ["Ya existe una sede con este nombre. Usa otro nombre."]},
        facility_field=None,
        write_roles=_ADMIN_ONLY,
        write_denied_detail="Solo un administrador puede crear ni editar sedes.",
        create_guard=_facility_limit_rejection,
        after_delete=_drop_facility_permissions,
    ),
    # A place goes after its facility and before the records that name it.
    SyncModel(
        key="locations",
        model=Location,
        read_serializer=LocationSyncSerializer,
        write_serializer=LocationSyncWriteSerializer,
        audit_name="Location",
        duplicate_error={"name": ["Ya existe una ubicación con ese nombre en esta sede."]},
        before_update=_rename_location_everywhere,
    ),
    SyncModel(
        key="animals",
        model=Animal,
        read_serializer=AnimalSyncSerializer,
        write_serializer=AnimalSyncWriteSerializer,
        audit_name="Animal",
        duplicate_error={"code": ["Ya existe un animal con este código en esta finca."]},
    ),
    SyncModel(
        key="crops",
        model=Crop,
        read_serializer=CropSyncSerializer,
        write_serializer=CropSyncWriteSerializer,
        audit_name="Crop",
        duplicate_error={"code": ["Ya existe un cultivo con este código en esta finca."]},
        reconcile_create=_reconcile_crop_code,
    ),
    SyncModel(
        key="supplies",
        model=Supply,
        read_serializer=SupplySyncSerializer,
        write_serializer=SupplySyncWriteSerializer,
        audit_name="Supply",
        duplicate_error={"name": ["Ya existe un insumo con ese nombre en esta sede."]},
        after_create=_record_initial_stock,
        after_update=_apply_offline_stock,
        stale_update=_apply_stale_stock,
        outdated_fields=_outdated_absolute_stock,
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
    # After its tool. Each change moves the tool's last maintenance and cost, the
    # same as the REST endpoint does.
    SyncModel(
        key="tool_maintenances",
        model=ToolMaintenance,
        read_serializer=ToolMaintenanceSyncSerializer,
        write_serializer=ToolMaintenanceSyncWriteSerializer,
        audit_name="ToolMaintenance",
        duplicate_error={"detail": ["No se pudo guardar este mantenimiento."]},
        facility_field="tool__facility",
        creator_field="created_by",
        allowed_plans=_PROFESSIONAL_PLANS,
        after_create=lambda ctx, maintenance: refresh_tool_summary(maintenance.tool),
        after_update=lambda ctx, maintenance, record: refresh_tool_summary(maintenance.tool),
        after_delete=lambda ctx, maintenance: transaction.on_commit(
            lambda: refresh_tool_summary(maintenance.tool)
        ),
    ),
    SyncModel(
        key="suppliers",
        model=Supplier,
        read_serializer=SupplierSyncSerializer,
        write_serializer=SupplierSyncWriteSerializer,
        audit_name="Supplier",
        duplicate_error={"name": ["Ya existe un proveedor con este nombre."]},
        facility_field=None,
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
        prefetch=("animals",),
        after_create=_consume_batch_supplies,
        before_update=_settle_batch_supplies,
        after_update=lambda ctx, batch, record: refresh_batch_status(batch),
        after_delete=_return_batch_supplies,
    ),
    SyncModel(
        key="batch_movements",
        model=BatchMovement,
        read_serializer=BatchMovementSyncSerializer,
        write_serializer=BatchMovementSyncWriteSerializer,
        audit_name="BatchMovement",
        duplicate_error={"detail": ["No se pudo guardar esta salida."]},
        facility_field="batch__facility",
        creator_field="created_by",
        after_create=_check_batch_movement,
        after_delete=_refresh_movement_batch,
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
        after_delete=_return_vaccine_stock,
    ),
    SyncModel(
        key="purchases",
        model=Purchase,
        read_serializer=PurchaseSyncSerializer,
        write_serializer=PurchaseSyncWriteSerializer,
        audit_name="Purchase",
        duplicate_error={"detail": ["No se pudo guardar esta compra."]},
        creator_field="created_by",
        prefetch=("items",),
        allowed_plans=_PROFESSIONAL_PLANS,
    ),
    # Semilla money records. A worker goes before what names it, and a payment
    # after the sale, expense or purchase it settles.
    SyncModel(
        key="workers",
        model=Worker,
        read_serializer=WorkerSyncSerializer,
        write_serializer=WorkerSyncWriteSerializer,
        audit_name="Worker",
        duplicate_error={"detail": ["No se pudo guardar este trabajador."]},
    ),
    SyncModel(
        key="sales",
        model=Sale,
        read_serializer=SaleSyncSerializer,
        write_serializer=SaleSyncWriteSerializer,
        audit_name="Sale",
        duplicate_error={"detail": ["No se pudo guardar esta venta."]},
        creator_field="created_by",
    ),
    SyncModel(
        key="expenses",
        model=Expense,
        read_serializer=ExpenseSyncSerializer,
        write_serializer=ExpenseSyncWriteSerializer,
        audit_name="Expense",
        duplicate_error={"detail": ["No se pudo guardar este gasto."]},
        creator_field="created_by",
        prefetch=("health_events",),
    ),
    SyncModel(
        key="work_logs",
        model=WorkLog,
        read_serializer=WorkLogSyncSerializer,
        write_serializer=WorkLogSyncWriteSerializer,
        audit_name="WorkLog",
        duplicate_error={"detail": ["No se pudo guardar este registro de horas."]},
    ),
    SyncModel(
        key="payments",
        model=Payment,
        read_serializer=PaymentSyncSerializer,
        write_serializer=PaymentSyncWriteSerializer,
        audit_name="Payment",
        duplicate_error={"detail": ["No se pudo guardar este pago."]},
        creator_field="created_by",
    ),
    SyncModel(
        key="losses",
        model=LossRecord,
        read_serializer=LossRecordSyncSerializer,
        write_serializer=LossRecordSyncWriteSerializer,
        audit_name="LossRecord",
        duplicate_error={"detail": ["No se pudo guardar esta pérdida."]},
        allowed_plans=_PROFESSIONAL_PLANS,
        creator_field="recorded_by",
    ),
)

SYNC_KEYS = tuple(spec.key for spec in SYNC_MODELS)


def plan_allows(tenant, spec):
    """Si el plan del tenant abre este modelo. Es la única regla de plan de
    `/sync/`: el push (`_write_rejection`, `_delete_rejection`), el pull
    (`build_pull`) y la re-entrega al subir de plan la leen de aquí, y el corte
    de cada modelo vive en `SyncModel.allowed_plans`. Un modelo sin
    `allowed_plans` está abierto a todos los planes."""
    return spec.allowed_plans is None or tenant.plan in spec.allowed_plans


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


def facility_scope(user):
    """El alcance por sede del usuario como viaja en el pull: `None` si no está
    acotado (el admin nunca lo está) o la lista ordenada de los ids de sus
    sedes, vacía si está acotado y no le queda ninguna. Es
    `permitted_facility_ids` en JSON: nunca se compara con `if not ...`."""
    permitted = permitted_facility_ids(user)
    if permitted is None:
        return None
    return sorted(str(pk) for pk in permitted)


def build_pull(tenant, user, params):
    """Filas cambiadas desde `last_sync`, a lo sumo `PAGE_SIZE` por modelo.

    Cuando un modelo tiene más, la respuesta lleva `<key>_has_more` y
    `<key>_cursor`; el cliente repite el pull con `<key>_cursor` (y `models`
    para no volver a pedir los modelos ya completos) hasta agotarlos.

    Un modelo que el plan del tenant no abre (`plan_allows`, la regla del push
    y del REST) viaja como lista vacía: la clave sigue en la respuesta, sin
    filas, sin `<key>_has_more` ni `<key>_cursor` y sin error, porque el pull
    es de un dispositivo que sincroniza todos los modelos y no debe fallar por
    uno. Al subir de plan, `redeliver_unlocked_models` deja esas filas por
    delante de cualquier `last_sync` para que el pull siguiente las entregue.

    `facility_scope` dice con qué alcance por sede se recortaron las filas
    (`facility_scope()`). Un cambio de ese alcance no toca ninguna fila, así
    que el pull incremental no lo delata: cuando a un usuario le retiran una
    sede sus filas simplemente dejan de venir, y las de una sede que gana
    quedan detrás de su `last_sync`. El cliente guarda el alcance de su último
    pull y, si el que llega es otro, pide todo de nuevo y quita lo que ya no
    le corresponde. Se lee antes que las filas: si el alcance cambia a mitad
    de la respuesta, lo anunciado es el anterior y el pull siguiente lo nota.
    Solo informa: lo que el usuario puede leer lo sigue decidiendo
    `scope_to_permitted_facilities`, modelo por modelo.
    """
    last_sync = parse_sync_timestamp(params.get("last_sync"))
    payload = {
        "server_timestamp": timezone.now().isoformat(),
        "facility_scope": facility_scope(user),
    }

    for spec in _requested_specs(params.get("models")):
        if not plan_allows(tenant, spec):
            payload[spec.key] = []
            continue
        qs = spec.model.objects.filter(tenant=tenant)
        if spec.facility_field:
            qs = scope_to_permitted_facilities(qs, user, field=spec.facility_field)
        if spec.prefetch:
            qs = qs.prefetch_related(*spec.prefetch)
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


def redeliver_unlocked_models(tenant, previous_plan):
    """Al pasar de un plan sin acceso a uno con acceso, deja las filas de esos
    modelos por delante de cualquier `last_sync`.

    El pull es incremental (`updated_at > last_sync`) y el cliente guarda el
    `server_timestamp` de cada pull como su siguiente `last_sync`, también el
    de los que trajeron `[]` por el plan. Sin esto, las filas que el tenant ya
    tenía quedarían detrás de ese corte y solo llegarían a un dispositivo
    nuevo. Se mueve `updated_at` (no `version`: no es una edición) de las
    filas del tenant, borradas incluidas, para que el pull siguiente las
    entregue una vez. Devuelve las claves de los modelos re-entregados.
    """
    now = timezone.now()
    redelivered = []
    for spec in SYNC_MODELS:
        if spec.allowed_plans is None or previous_plan in spec.allowed_plans:
            continue
        if not plan_allows(tenant, spec):
            continue
        spec.model.objects.filter(tenant=tenant).update(updated_at=now)
        redelivered.append(spec.key)
    return redelivered


# ── Push ─────────────────────────────────────────────────────────────────────


@dataclass
class _Ctx:
    request: object
    tenant: object
    user: object
    role: str | None
    permitted: set | None
    # Avisos de registros que sí se aceptaron (`warnings` de la respuesta): lo
    # que un `after_create` no pudo hacer sin que eso rechace el registro.
    warnings: list = field(default_factory=list)


@dataclass
class _Outcome:
    accepted: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    reconciled: list = field(default_factory=list)


@dataclass
class _Rejection:
    detail: str
    errors: dict | None = None
    code: str | None = None


def _plain_errors(errors):
    """`serializer.errors` trae ErrorDetail y, en listas anidadas, dicts: todo a
    tipos JSON planos para que el cliente no dependa de cómo los renderiza DRF.

    Un `int`/`float`/`bool` ya es un tipo JSON plano (por ejemplo, el
    `available`/`requested` que `BatchInsufficientSuppliesError` fija después
    del `__init__` para que no pase por la conversión a texto de
    `ValidationError`): se conserva tal cual. `ErrorDetail` es subclase de
    `str`, así que sigue cayendo en el `str()` genérico de abajo.
    """
    if isinstance(errors, dict):
        return {str(k): _plain_errors(v) for k, v in errors.items()}
    if isinstance(errors, list):
        return [_plain_errors(v) for v in errors]
    if isinstance(errors, bool | int | float):
        return errors
    return str(errors)


def _validation_rejection(errors):
    """Construye el `_Rejection` de un `ValidationError`. Un error con clave
    raíz `detail` (Caso 3 del contrato: stock insuficiente y similares) usa
    ese mensaje tal cual, con el resto del dict (`insufficient_supplies`,
    `available`, ...) como `errors`; antes solo se miraba `non_field_errors`,
    así que un `detail` como el de `_consume_batch_supplies` caía al mensaje
    genérico y perdía la razón real del rechazo."""
    errors = _plain_errors(errors)
    if not isinstance(errors, dict):
        errors = {"non_field_errors": errors if isinstance(errors, list) else [errors]}
    top_detail = errors.pop("detail", None)
    if top_detail is not None:
        detail = " ".join(top_detail) if isinstance(top_detail, list) else str(top_detail)
        return _Rejection(detail, errors or None)
    top = errors.pop("non_field_errors", None)
    detail = " ".join(top) if isinstance(top, list) and top else _FIELD_ERROR_SUMMARY
    code = None
    if FACILITY_REQUIRED_MSG in (errors.get("facility") or []):
        # Sede obligatoria: el cliente offline lo distingue por `code` para llevar
        # al usuario a crear la sede, y `detail` dice qué hacer.
        detail, code = FACILITY_REQUIRED_MSG, FACILITY_REQUIRED_CODE
    return _Rejection(detail, errors or None, code=code)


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
    if ctx.role not in spec.write_roles:
        return _Rejection(spec.write_denied_detail)
    if not plan_allows(ctx.tenant, spec):
        return _Rejection("Este módulo no está disponible en tu plan.")
    return None


def _delete_rejection(ctx, spec):
    if ctx.role not in spec.delete_roles:
        return _Rejection("Solo un administrador puede eliminar registros.")
    if not plan_allows(ctx.tenant, spec):
        return _Rejection("Este módulo no está disponible en tu plan.")
    return None


def _in_scope(ctx, spec, instance):
    if ctx.permitted is None or spec.facility_field is None:
        return True
    qs = scope_to_permitted_facilities(
        spec.model.objects.filter(pk=instance.pk), ctx.user, field=spec.facility_field
    )
    return qs.exists()


def _facility_rejection(ctx, spec, validated, instance):
    """Una sede asignada tiene que ser una de las permitidas. Sin sede se admite,
    igual que en REST: el registro queda en el consolidado."""
    if ctx.permitted is None or spec.facility_field is None:
        return None
    if spec.facility_field == "animal__facility":
        animal = validated.get("animal", getattr(instance, "animal", None))
        facility_id = getattr(animal, "facility_id", None)
        field_name, message = "animal", "No tienes acceso a la sede de este animal."
    elif spec.facility_field == "batch__facility":
        batch = validated.get("batch", getattr(instance, "batch", None))
        facility_id = getattr(batch, "facility_id", None)
        field_name, message = "batch", "No tienes acceso a la sede de este lote."
        if facility_id is None:
            return _Rejection(message, {field_name: [message]})
    elif spec.facility_field == "tool__facility":
        tool = validated.get("tool", getattr(instance, "tool", None))
        facility_id = getattr(tool, "facility_id", None)
        field_name, message = "tool", "No tienes acceso a la sede de esta herramienta."
        if facility_id is None:
            return _Rejection(message, {field_name: [message]})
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
    batch = current_batch()
    mark = batch.mark() if batch is not None else 0
    warned = len(ctx.warnings)
    try:
        with transaction.atomic():
            if not created and spec.before_update:
                spec.before_update(ctx, serializer.instance, serializer.validated_data)
            obj = serializer.save(**kwargs)
            if created and spec.after_create:
                spec.after_create(ctx, obj)
            elif not created and spec.after_update:
                spec.after_update(ctx, obj, record or {})
    except IntegrityError:
        _discard_activity(batch, mark)
        del ctx.warnings[warned:]
        logger.error("Sync push: duplicate %s %s", spec.key, record_id)
        return None, _Rejection(_FIELD_ERROR_SUMMARY, spec.duplicate_error)
    except ValidationError as exc:
        _discard_activity(batch, mark)
        del ctx.warnings[warned:]
        logger.error("Sync push: %s %s refused while saving", spec.key, record_id)
        return None, _validation_rejection(exc.detail)
    return obj, None


def _discard_activity(batch, mark):
    """El savepoint deshizo el guardado: su actividad no debe quedar registrada."""
    if batch is not None:
        batch.discard_since(mark)


def _apply_stale(ctx, spec, record, instance, record_id):
    """`stale_update` en un savepoint, como `_save`: si no alcanza el stock se
    rechaza el registro sin deshacer el resto del lote."""
    try:
        with transaction.atomic():
            spec.stale_update(ctx, instance, record)
    except ValidationError as exc:
        logger.error("Sync push: stale %s %s refused", spec.key, record_id)
        return _validation_rejection(exc.detail)
    return None


def _create(ctx, spec, record, record_id):
    """Crea el registro. Devuelve `(rechazo, reconciliado)`: lo segundo es la
    entrada de `reconciled` si el servidor cambió algún campo (`SyncModel.
    reconcile_create`), o None."""
    rejection = _write_rejection(ctx, spec)
    if rejection:
        return rejection, None
    if spec.create_guard:
        rejection = spec.create_guard(ctx)
        if rejection:
            return rejection, None
    serializer = spec.write_serializer(data=record, context={"request": ctx.request})
    if not serializer.is_valid():
        return _validation_rejection(serializer.errors), None
    rejection = _facility_rejection(ctx, spec, serializer.validated_data, None)
    if rejection:
        return rejection, None

    kwargs = {"tenant": ctx.tenant, "id": record_id}
    if spec.has_responsible and ctx.role != "admin":
        # Como en REST: quien no es admin queda como responsable de lo que crea.
        kwargs["responsible"] = ctx.user
    if spec.creator_field:
        kwargs[spec.creator_field] = ctx.user
    changes = spec.reconcile_create(ctx, serializer.validated_data) if spec.reconcile_create else {}
    kwargs.update({name: final for name, (_, final) in changes.items()})
    obj, rejection = _save(ctx, spec, serializer, record_id, created=True, **kwargs)
    if rejection:
        return rejection, None
    log_action(ctx.user, "CREATE", spec.audit_name, obj.pk)
    if not changes:
        return None, None
    logger.info("Sync push: %s %s reconciled %s", spec.key, record_id, sorted(changes))
    return None, {
        "model": spec.key,
        "id": str(record_id),
        "changes": {
            name: {"sent": sent, "final": final} for name, (sent, final) in changes.items()
        },
        "record": spec.read_serializer(obj).data,
    }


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
        # La copia del servidor, para que el cliente deshaga su cambio local.
        # No viaja la de un modelo que el plan no abre: el pull tampoco la
        # entrega (`build_pull`), y sin ella el cliente quita la fila y pide un
        # pull completo, que deja fuera las demás del modelo.
        copy = instance is not None and plan_allows(ctx.tenant, spec)
        entry = {
            "model": spec.key,
            "id": str(record_id),
            "detail": rejection.detail,
            "record": spec.read_serializer(instance).data if copy else None,
        }
        if rejection.errors:
            entry["errors"] = rejection.errors
        if rejection.code:
            entry["code"] = rejection.code
        outcome.rejected.append(entry)
        logger.warning("Sync push rejected %s %s", spec.key, record_id)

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
        rejection, reconciled = _create(ctx, spec, record, record_id)
        if rejection:
            reject(rejection)
        else:
            outcome.accepted.append(str(record_id))
            if reconciled:
                outcome.reconciled.append(reconciled)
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
        if spec.after_delete:
            try:
                with transaction.atomic():
                    spec.after_delete(ctx, instance)
            except ValidationError as exc:
                reject(_validation_rejection(exc.detail), instance)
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
        if instance.deleted_at is None and spec.stale_update is not None:
            rejection = _apply_stale(ctx, spec, record, instance, record_id)
            instance.refresh_from_db()
            if rejection:
                reject(rejection, instance)
                return
        # El servidor gana: el cliente recibe la copia vigente (borrada o no).
        outcome.conflicts.append(spec.read_serializer(instance).data)
        return

    outdated = spec.outdated_fields(instance, record) if spec.outdated_fields else ()
    if outdated:
        record = {name: value for name, value in record.items() if name not in outdated}
    rejection = _update(ctx, spec, record, instance, record_id)
    if rejection:
        instance.refresh_from_db()
        reject(rejection, instance)
    elif outdated:
        # Lo demás se guardó; lo que perdió vuelve con la copia del servidor.
        instance.refresh_from_db()
        outcome.conflicts.append(spec.read_serializer(instance).data)
    else:
        outcome.accepted.append(str(record_id))


def apply_push(request, tenant, data):
    """Aplica el outbox del cliente: `{<key>: [registros]}`.

    Responde `accepted` (ids guardados), `conflicts` (copias del servidor cuando
    su versión es más nueva, o cuando parte de lo enviado perdió contra ella:
    `SyncModel.outdated_fields`) y `rejected` (`{model, id, detail, errors?,
    record}` por cada registro que no pasó rol, plan, sede o validación).
    Un registro que falla por un error inesperado no aparece en ninguna lista:
    el cliente lo conserva y lo reintenta. `warnings` (`{model, id, code,
    detail, ...}`) son avisos de registros que sí están en `accepted`: hoy, la
    dosis de una vacunación que no se descontó por falta de stock.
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

    # Un push puede traer cientos de registros (p. ej. una importación CSV hecha
    # sin conexión): la actividad se resume por modelo en vez de una entrada por fila.
    with activity_batch():
        _apply_all(ctx, data, outcome)

    return {
        "server_timestamp": server_timestamp,
        "conflicts": outcome.conflicts,
        "accepted": outcome.accepted,
        "rejected": outcome.rejected,
        "reconciled": outcome.reconciled,
        "warnings": ctx.warnings,
    }


def _apply_all(ctx, data, outcome):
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
                logger.warning("Sync push: invalid id for %s", spec.key)
                outcome.rejected.append(
                    {
                        "model": spec.key,
                        "id": str(raw_id),
                        "detail": "El id del registro no es válido.",
                        "record": None,
                    }
                )
                continue
            batch = current_batch()
            mark = batch.mark() if batch is not None else 0
            warned = len(ctx.warnings)
            try:
                with transaction.atomic():
                    _apply_record(ctx, spec, record, record_id, outcome)
            except Exception:
                _discard_activity(batch, mark)
                del ctx.warnings[warned:]
                logger.error("Sync push error for %s %s", spec.key, record_id)
