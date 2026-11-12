import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework.exceptions import ErrorDetail, NotFound, ValidationError

from core.audit import log_action
from core.mixins import next_version
from facilities.services import resolve_facility, scope_to_permitted_facilities
from inventory.models import StockMovement, Supply
from inventory.services import decrease_supply_stock

from .models import CATEGORY_GROUPS, ProductionBatch


def get_filtered_batches(tenant, params, user=None) -> object:
    qs = ProductionBatch.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)

    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    if params.get("product_type"):
        valid_types = ProductionBatch.ProductType.values
        if params["product_type"] not in valid_types:
            raise ValidationError({"product_type": f"Valor inválido. Opciones: {valid_types}."})
        qs = qs.filter(product_type=params["product_type"])

    # Sin `category_group` se sigue devolviendo el consolidado de las dos
    # mitades, que es como respondía siempre. Se combina con `product_type`:
    # el que sea más estrecho manda.
    if params.get("category_group"):
        group = params["category_group"]
        if group not in CATEGORY_GROUPS:
            raise ValidationError(
                {"category_group": (f"Valor inválido. Opciones: {sorted(CATEGORY_GROUPS)}.")}
            )
        qs = qs.filter(product_type__in=CATEGORY_GROUPS[group])

    for key in ("date__gte", "date__lte"):
        if params.get(key):
            try:
                datetime.strptime(params[key], "%Y-%m-%d")
            except ValueError:
                raise ValidationError({"date": "Formato inválido. Use YYYY-MM-DD."}) from None

    if params.get("date__gte"):
        qs = qs.filter(date__gte=params["date__gte"])
    if params.get("date__lte"):
        qs = qs.filter(date__lte=params["date__lte"])

    return qs


def group_insufficient_supplies(supply_items):
    """Agrupa `supply_items` (lista de tuplas `(supply, quantity)`, una por
    línea de `supplies_used`) por insumo y compara el stock contra la suma de
    sus líneas, no contra cada una por separado.

    Un mismo insumo repetido en dos líneas de un lote pasaba la validación
    línea por línea (cada línea cabía sola) y fallaba al descontar la suma;
    agrupar antes de comparar cierra ese hueco. Usado tanto por el `create`
    REST (`production/views.py`) como por el push de sync
    (`sync/services.py:_consume_batch_supplies`), para no duplicar la regla.

    Devuelve la lista de insumos cuyo total pedido no cabe en el stock
    disponible (vacía si todos alcanzan), con la forma del Caso 3 del
    contrato de errores (`docs/API.md`): `supply_id`, `supply_name`,
    `available` y `requested` (la suma agrupada, no la de una sola línea).
    """
    totals: dict[str, dict] = {}
    for supply, quantity in supply_items:
        key = str(supply.pk)
        entry = totals.setdefault(key, {"supply": supply, "requested": Decimal("0")})
        entry["requested"] += Decimal(str(quantity))

    insufficient = []
    for entry in totals.values():
        supply = entry["supply"]
        requested = entry["requested"]
        if supply.quantity < requested:
            insufficient.append(
                {
                    "supply_id": str(supply.id),
                    "supply_name": supply.name,
                    "available": float(supply.quantity),
                    "requested": float(requested),
                }
            )
    return insufficient


class BatchInsufficientSuppliesError(ValidationError):
    """Stock insuficiente para uno o más insumos de un lote (agrupado, ver
    `group_insufficient_supplies`), con la forma del Caso 3 del contrato de
    errores: `{"detail": "...", "insufficient_supplies": [...]}`.

    Mismo patrón que `InsufficientStockError` (`inventory/services.py`):
    `ValidationError` convierte cada valor de un dict en texto (ErrorDetail)
    durante su `__init__`, así que `available`/`requested` de cada entrada
    llegarían como `"5.0"` en vez de `5.0`. El dict con los números reales se
    fija después del `__init__`, cuando ya no hay conversión que lo toque.
    """

    def __init__(self, insufficient):
        message = (
            "Stock insuficiente para uno o más insumos requeridos en el lote. "
            "Revisa las cantidades disponibles antes de registrar la producción."
        )
        super().__init__(message)
        self.detail = {
            "detail": ErrorDetail(message, code="insufficient_stock"),
            "insufficient_supplies": insufficient,
        }


def consumable_supplies(tenant, user):
    """Los insumos que un lote puede descontar: del tenant, vivos y de una sede
    que el usuario tiene permitida.

    Es el mismo recorte que aplica `decrease-stock` a través del queryset de
    insumos, así que registrar la producción por aquí no abre una puerta que
    ese endpoint cierra.
    """
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    return scope_to_permitted_facilities(qs, user)


def get_consumable_supply(tenant, supply_id, user):
    """El insumo de `consumable_supplies` con ese id. Lanza
    `Supply.DoesNotExist` si no hay coincidencia."""
    return consumable_supplies(tenant, user).get(pk=supply_id)


def consume_supply_for_batch(tenant, supply, quantity, user, batch):
    """Descuenta `quantity` de `supply` y deja el movimiento de salida.

    `decrease_supply_stock` solo toca la cantidad; sin el `StockMovement` el
    consumo de la producción no aparecería en el historial del insumo, que sí
    lo registraba cuando el front descontaba con `decrease-stock`. Debe
    llamarse dentro de `transaction.atomic()`.
    """
    info = decrease_supply_stock(tenant, supply, quantity, "produccion_registrada", user)
    cantidad = Decimal(str(quantity))
    cantidad_nueva = Decimal(str(info["remaining"]))
    StockMovement.objects.create(
        tenant=tenant,
        supply_id=supply.pk,
        user=user,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=cantidad,
        cantidad_anterior=cantidad_nueva + cantidad,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.PRODUCCION_REGISTRADA,
        nota=f"Lote {batch.batch_code}",
    )
    return info


# ── Stock de un lote ya creado: editar y borrar ─────────────────────────────────

_STOCK_STEP = Decimal("0.001")


def batch_supply_totals(supplies_used):
    """Lo que un lote consume de cada insumo: `{supply_id: cantidad}`, la suma
    de sus líneas con `supply_id`, agrupada como en el alta.

    Es la lectura de `supplies_used` que usan el update y el borrado para saber
    qué tiene descontado el lote. Una línea sin `supply_id` (texto libre, o un
    lote anterior al vínculo con el inventario) no descontó nada y no cuenta.
    Tampoco una línea guardada con un id o una cantidad que no se pueden leer:
    ningún camino pudo descontarla. La cantidad se lee con `Decimal(str(x))`,
    nunca como `float`.
    """
    totals: dict[str, Decimal] = {}
    for item in supplies_used or []:
        if not isinstance(item, dict) or not item.get("supply_id"):
            continue
        try:
            key = str(uuid.UUID(str(item["supply_id"])))
            quantity = Decimal(str(item.get("quantity")))
        except ValueError, InvalidOperation:
            continue
        if not quantity.is_finite() or quantity <= 0:
            continue
        totals[key] = totals.get(key, Decimal("0")) + quantity
    return totals


def return_supply_from_batch(tenant, supply, quantity, user, nota):
    """Devuelve `quantity` a `supply` y deja el movimiento de entrada.

    Es el inverso de `consume_supply_for_batch`: misma razón ("Producción
    registrada", así que filtrar el historial por ella da el consumo neto de la
    producción), sin `unit_cost` (devolver un consumo no es una compra: no es
    gasto ni ingreso en Finanzas) y sin subir `version` del insumo, solo
    `updated_at` para que el pull de /sync/ entregue el stock nuevo. `supply`
    es la fila ya bloqueada (`select_for_update`) dentro de la transacción.
    """
    cantidad_anterior = supply.quantity
    cantidad_nueva = cantidad_anterior + quantity
    supply.quantity = cantidad_nueva
    supply.save(update_fields=["quantity", "updated_at"])
    StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=user,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=quantity,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.PRODUCCION_REGISTRADA,
        nota=nota,
    )
    log_action(user, "UPDATE", "Supply", supply.pk)
    return {
        "supply_id": str(supply.pk),
        "supply_name": supply.name,
        "quantity_returned": float(quantity),
        "remaining": float(cantidad_nueva),
    }


def settle_batch_supplies(tenant, user, batch, previous, current, *, deleting=False):
    """Mueve el stock por la diferencia, insumo por insumo, entre lo que el
    lote tenía guardado (`previous`) y lo que va a tener (`current`).

    El servidor es el dueño del efecto de un lote sobre el stock durante toda
    su vida: el alta descuenta, y aquí el update aplica la diferencia y el
    borrado (`current` vacío, `deleting=True`) devuelve todo. Por insumo:

    - bajó o salió del lote: se devuelve la diferencia, con un movimiento de
      entrada "Producción registrada" (`return_supply_from_batch`);
    - subió o entró al lote: se descuenta la diferencia, con el mismo
      movimiento de salida que el alta (`consume_supply_for_batch`).

    La diferencia sale de `previous`, que quien llama lee de la fila del lote
    ya bloqueada, dentro de la misma transacción en la que guarda `current`.
    Por eso repetir la misma escritura (un push de /sync/ reenviado, un doble
    clic) no mueve nada: la segunda vez lo guardado ya es lo que llega.

    Reglas de cada insumo:

    - Descontar exige lo mismo que el alta (`consumable_supplies`): vivo y en
      una sede permitida para el usuario. Si no, `ValidationError` sobre
      `supplies_used`.
    - Sin stock para lo que se pide de más, `BatchInsufficientSuppliesError`
      (Caso 3: `detail` + `insufficient_supplies`), con `requested` = lo que
      falta por descontar, no el total de la línea. Se valida con las filas
      bloqueadas y antes de mover nada.
    - Devolver nunca falla ni depende de la sede: deshace un consumo del propio
      lote, que el usuario sí puede editar. A un insumo borrado no se le
      devuelve nada, ni queda movimiento, igual que al borrar una vacuna
      (`return_vaccine_supply`): ese stock salió del inventario con él.

    Debe correr dentro de `transaction.atomic()`. Devuelve lo movido.
    """
    before = batch_supply_totals(previous)
    after = batch_supply_totals(current)
    deltas = {}
    for key in before.keys() | after.keys():
        delta = (after.get(key, Decimal("0")) - before.get(key, Decimal("0"))).quantize(_STOCK_STEP)
        if delta != 0:
            deltas[key] = delta
    if not deltas:
        return []

    # Todas las filas de una vez y en orden de id: dos ediciones que tocan los
    # mismos insumos los bloquean en el mismo orden, sin interbloqueo entre ellas.
    locked = {
        str(supply.pk): supply
        for supply in Supply.objects.select_for_update()
        .filter(tenant=tenant, pk__in=list(deltas))
        .order_by("pk")
    }
    increases = sorted(key for key, delta in deltas.items() if delta > 0)
    allowed = {
        str(pk)
        for pk in consumable_supplies(tenant, user)
        .filter(pk__in=increases)
        .values_list("pk", flat=True)
    }
    for key in increases:
        if key not in allowed:
            raise ValidationError(
                {"supplies_used": [f"El insumo con ID {key} no existe en tu inventario."]}
            )
    insufficient = group_insufficient_supplies([(locked[key], deltas[key]) for key in increases])
    if insufficient:
        raise BatchInsufficientSuppliesError(insufficient)

    code = batch.batch_code or batch.pk
    motivo = "borrado" if deleting else "edición"
    moved = []
    for key in sorted(deltas):
        delta = deltas[key]
        if delta > 0:
            moved.append(consume_supply_for_batch(tenant, locked[key], delta, user, batch))
            continue
        supply = locked.get(key)
        if supply is None or supply.deleted_at is not None:
            continue
        moved.append(
            return_supply_from_batch(
                tenant, supply, -delta, user, f"Devolución por {motivo} del lote {code}"
            )
        )
    return moved


def _lock_live_batch(tenant, batch):
    """La fila del lote, bloqueada y vuelta a leer. De dos escrituras
    simultáneas del mismo lote, la segunda espera aquí y calcula su diferencia
    sobre lo que dejó la primera; si la primera lo borró, `404`, igual que un
    lote inexistente."""
    locked = (
        ProductionBatch.objects.select_for_update()
        .filter(pk=batch.pk, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        raise NotFound("El lote no existe o ya fue eliminado.")
    return locked


def update_batch(serializer, tenant, user):
    """Guarda el PUT/PATCH de un lote y, en la misma transacción, mueve el stock
    por lo que cambió en `supplies_used` (`settle_batch_supplies`): si el stock
    no alcanza o un insumo no se puede descontar, ni el lote ni el stock cambian.

    Sin `supplies_used` en el cuerpo no hay nada que comparar y el stock no se
    toca. El serializer guarda sobre la fila bloqueada, no sobre la copia que
    la vista leyó antes: los campos que este update no trae conservan lo que
    dejó una escritura simultánea, `supplies_used` incluido, y lo guardado
    sigue siendo lo descontado. Sube `version` como `VersionedUpdateMixin`.
    """
    with transaction.atomic():
        locked = _lock_live_batch(tenant, serializer.instance)
        if "supplies_used" in serializer.validated_data:
            settle_batch_supplies(
                tenant,
                user,
                locked,
                locked.supplies_used,
                serializer.validated_data["supplies_used"],
            )
        serializer.instance = locked
        return serializer.save(version=next_version())


def return_batch_supplies(tenant, batch, user):
    """Devuelve a cada insumo todo lo que el lote tiene descontado. `batch` es
    la fila bloqueada y todavía viva; corre en la transacción de su borrado."""
    return settle_batch_supplies(tenant, user, batch, batch.supplies_used, [], deleting=True)


def delete_batch(tenant, batch, user):
    """Borrado suave de un lote que devuelve a los insumos lo que tenía
    descontado (`return_batch_supplies`), en una sola transacción: si algo
    falla, ni el lote se borra ni el stock se mueve.

    La fila se bloquea y se vuelve a leer: de dos borrados simultáneos del
    mismo lote, el segundo lo encuentra ya borrado y responde `404`, sin
    devolver el stock otra vez.
    """
    with transaction.atomic():
        locked = _lock_live_batch(tenant, batch)
        returned = return_batch_supplies(tenant, locked, user)
        locked.soft_delete()
    return returned
