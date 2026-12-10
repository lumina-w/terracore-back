import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import models, transaction
from rest_framework.exceptions import ErrorDetail, NotFound, ValidationError

from core.audit import log_action
from core.mixins import next_version
from facilities.services import resolve_facility, scope_to_permitted_facilities
from inventory.models import StockMovement, Supply
from inventory.services import decrease_supply_stock
from production.models import CATEGORY_GROUPS, ProductionBatch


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
        qs = qs.filter(branch=CATEGORY_GROUPS[group])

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


def consume_supply_for_batch(tenant, supply, quantity, user, batch, unit_cost=None):
    """Descuenta `quantity` de `supply` y deja el movimiento de salida.

    `decrease_supply_stock` solo toca la cantidad; sin el `StockMovement` el
    consumo de la producción no aparecería en el historial del insumo, que sí
    lo registraba cuando el front descontaba con `decrease-stock`. Debe
    llamarse dentro de `transaction.atomic()`.
    """
    if supply.tenant_id != batch.tenant_id:
        raise ValidationError({"supplies_used": "El insumo no existe en tu inventario."})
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
        applied_unit_cost=unit_cost if unit_cost is not None else applied_unit_cost(batch, supply),
        batch=batch,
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


def applied_unit_cost(batch, supply):
    """The unit cost the batch carries for `supply`: the one stamped on its line
    (`stamp_applied_costs`), or the supply's current cost for an older line."""
    for item in batch.supplies_used or []:
        if isinstance(item, dict) and str(item.get("supply_id")) == str(supply.pk):
            if item.get("unit_cost") is not None:
                return Decimal(str(item["unit_cost"]))
    return supply.unit_cost


def stamp_applied_costs(tenant, supplies_used, previous=None):
    """Freeze on each linked line the supply's unit cost at the moment the
    consumption is recorded (`unit_cost`). A line of a supply the batch already
    consumed keeps the cost it was charged then, so a price change in the
    inventory never moves the cost of a batch already recorded."""
    kept = {}
    for item in previous or []:
        if isinstance(item, dict) and item.get("supply_id") and item.get("unit_cost") is not None:
            kept[str(item["supply_id"])] = item["unit_cost"]
    ids = {
        str(item["supply_id"])
        for item in supplies_used or []
        if isinstance(item, dict) and item.get("supply_id")
    }
    costs = {
        str(pk): cost
        for pk, cost in Supply.objects.filter(tenant=tenant, pk__in=ids).values_list(
            "pk", "unit_cost"
        )
    }
    out = []
    for item in supplies_used or []:
        if isinstance(item, dict) and item.get("supply_id"):
            key = str(item["supply_id"])
            cost = kept.get(key, costs.get(key))
            if cost is not None:
                item = {**item, "unit_cost": float(cost)}
        out.append(item)
    return out


def return_supply_from_batch(tenant, supply, quantity, user, nota, batch_id=None):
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
        batch_id=batch_id,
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
    motivo = "anulación" if batch.voided_at else "borrado" if deleting else "edición"
    moved = []
    for key in sorted(deltas):
        delta = deltas[key]
        if delta > 0:
            cost = next(
                (
                    item.get("unit_cost")
                    for item in current or []
                    if isinstance(item, dict) and str(item.get("supply_id")) == key
                ),
                None,
            )
            moved.append(
                consume_supply_for_batch(
                    tenant,
                    locked[key],
                    delta,
                    user,
                    batch,
                    unit_cost=Decimal(str(cost)) if cost is not None else None,
                )
            )
            continue
        supply = locked.get(key)
        if supply is None or supply.deleted_at is not None:
            continue
        moved.append(
            return_supply_from_batch(
                tenant,
                supply,
                -delta,
                user,
                f"Devolución por {motivo} del lote {code}",
                batch_id=batch.pk,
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
        if locked.voided_at is not None:
            raise ValidationError({"detail": "El lote está anulado: ya no se puede editar."})
        if "quantity" in serializer.validated_data:
            ensure_batch_quantity_fits(locked, serializer.validated_data["quantity"])
        if "supplies_used" in serializer.validated_data:
            settle_batch_supplies(
                tenant,
                user,
                locked,
                locked.supplies_used,
                serializer.validated_data["supplies_used"],
            )
        serializer.instance = locked
        saved = serializer.save(version=next_version())
        if "quantity" in serializer.validated_data:
            refresh_batch_status(saved)
        return saved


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
        # A voided batch already gave its supplies back.
        returned = [] if locked.voided_at else return_batch_supplies(tenant, locked, user)
        locked.soft_delete()
    return returned


# ── Origin of a batch: the animals or the crop cycle that produced it ───────────


def _same_place(a, b):
    return (a or "").strip().casefold() == (b or "").strip().casefold()


def _animal_present_on(animal, day, product_type):
    """Whether the animal was in the herd on `day`. Meat comes from an animal that
    left by slaughter (`beneficio`) on or before the batch date."""
    if animal.birth_date and animal.birth_date > day:
        return False
    if animal.acquired_at and animal.acquired_at > day:
        return False
    if animal.exited_at and animal.exited_at < day:
        return product_type == "carnes" and animal.exit_reason == "beneficio"
    return True


def validate_batch_origin(data, instance=None):
    """The rules of where a batch came from, on create and whenever the origin,
    the product, the place or the date is written. Returns the data to save
    (an agricultural batch takes its facility and location from its cycle).

    - Pecuaria: at least one animal (none for bee products, whose hives are not
      animals of the herd), each one compatible with the product
      (`catalog.animal_incompatibility`), in the batch's facility and location on
      the batch date (`Animal.location_on`), and in the herd that day.
    - Agrícola: one crop cycle of the batch's facility whose category yields the
      production type, planted on or before the batch date (a closed cycle is
      checked by the serializer), with a harvested area no larger than its own.
    """
    from rest_framework import serializers

    from production.catalog import AGRICOLA, PECUARIA, animal_incompatibility, crop_yields

    def current(key, default=None):
        if key in data:
            return data[key]
        if instance is None:
            return default
        if key == "animals":
            return list(instance.animals.all())
        return getattr(instance, key, default)

    # An edit checks the origin when it writes it, or when it moves what the
    # origin depends on (place, date, product) of a batch that has one. A batch
    # saved before origins existed edits its other fields without one.
    if instance is not None:

        def changes(key):
            if key not in data:
                return False
            if key == "animals":
                return {a.pk for a in data["animals"]} != set(
                    instance.animals.values_list("pk", flat=True)
                )
            return data[key] != getattr(instance, key)

        has_origin = instance.crop_id is not None or instance.animals.exists()
        writes_origin = any(changes(k) for k in ("animals", "crop", "product_type", "branch"))
        moves_origin = has_origin and any(changes(k) for k in ("product", "location", "date"))
        if not (writes_origin or moves_origin):
            return data

    branch = current("branch")
    product_type = current("product_type")
    product = current("product", "")
    day = current("date")
    facility = current("facility")
    facility_id = getattr(facility, "pk", facility)
    crop = current("crop")
    animals = current("animals", []) or []

    if branch == PECUARIA:
        if crop is not None:
            raise serializers.ValidationError(
                {"crop": "Un lote pecuario no se vincula a un ciclo de cultivo."}
            )
        if not animals and product_type != "apicolas":
            raise serializers.ValidationError(
                {"animals": "Selecciona al menos un animal que haya aportado al lote."}
            )
        location = current("location", "")
        for animal in animals:
            reason = animal_incompatibility(animal, product_type, product)
            if reason:
                raise serializers.ValidationError(
                    {"animals": f"{reason}: no puede producir {product or 'este producto'}."}
                )
            if day and not _animal_present_on(animal, day, product_type):
                raise serializers.ValidationError(
                    {"animals": f"{animal.code} no estaba en el hato el {day:%d/%m/%Y}."}
                )
            if day:
                where_facility, where = animal.location_on(day)
                if facility_id and where_facility and str(where_facility) != str(facility_id):
                    raise serializers.ValidationError(
                        {"animals": f"{animal.code} no estaba en la sede del lote ese día."}
                    )
                if location and not _same_place(where, location):
                    raise serializers.ValidationError(
                        {
                            "animals": (
                                f"{animal.code} estaba en {where or 'otra ubicación'} el "
                                f"{day:%d/%m/%Y}, no en {location}."
                            )
                        }
                    )
        return data

    if branch == AGRICOLA:
        if animals:
            raise serializers.ValidationError(
                {"animals": "Un lote agrícola se vincula a un ciclo de cultivo, no a animales."}
            )
        if crop is None:
            raise serializers.ValidationError(
                {"crop": "Selecciona el ciclo de cultivo del que salió el lote."}
            )
        if facility_id and crop.facility_id and str(crop.facility_id) != str(facility_id):
            raise serializers.ValidationError({"crop": f"El cultivo {crop.code} es de otra sede."})
        if not crop_yields(crop.type, product_type):
            raise serializers.ValidationError(
                {
                    "crop": (
                        f"El cultivo {crop.code} ({crop.get_type_display().lower()}) no produce "
                        f"{dict(ProductionBatch.ProductType.choices).get(product_type, product_type).lower()}."
                    )
                }
            )
        if day and crop.planting_date and crop.planting_date > day:
            raise serializers.ValidationError(
                {"crop": f"El cultivo {crop.code} se sembró después de la fecha del lote."}
            )
        area = current("area_hectares")
        if area is not None and crop.area_hectares is not None and area > crop.area_hectares:
            raise serializers.ValidationError(
                {
                    "area_hectares": (
                        f"El área cosechada no puede superar el área sembrada del ciclo "
                        f"({crop.area_hectares} ha)."
                    )
                }
            )
        data = {**data}
        if "crop" in data or instance is None:
            data["facility"] = crop.facility or facility
            data["location"] = crop.location or current("location", "")
        return data
    return data


# ── Stock of the batch itself: sales, exits and adjustments ─────────────────────


def movements_delta(batch):
    """What the batch's live exits and adjustments changed: exits subtract,
    adjustments add their signed quantity."""
    from django.db.models import Q, Sum

    from production.models import BatchMovement

    live = BatchMovement.objects.filter(batch=batch, deleted_at__isnull=True)
    totals = live.aggregate(
        out=Sum("quantity", filter=Q(kind=BatchMovement.Kind.SALIDA)),
        adj=Sum("quantity", filter=Q(kind=BatchMovement.Kind.AJUSTE)),
    )
    return (totals["adj"] or Decimal("0")) - (totals["out"] or Decimal("0"))


def refresh_batch_status(batch):
    """Recompute `status` from what is left: `agotado` at zero, `disponible`
    otherwise. A voided batch stays `anulado`. Writes only when it changes."""
    from finance.ledger import available_quantity

    if batch.voided_at is not None:
        new = ProductionBatch.Status.ANULADO
    else:
        new = (
            ProductionBatch.Status.AGOTADO
            if available_quantity(batch) <= 0
            else ProductionBatch.Status.DISPONIBLE
        )
    if batch.status != new:
        batch.status = new
        batch.version = next_version()
        batch.save(update_fields=["status", "version", "updated_at"])
    return new


def record_batch_movement(tenant, user, batch, data):
    """Save an exit or an adjustment of a live, not voided batch. An exit cannot
    take more than what is left (sales included); an adjustment cannot leave the
    balance below zero. Recomputes the status in the same transaction."""
    from finance.ledger import available_quantity
    from production.models import BatchMovement

    with transaction.atomic():
        locked = _lock_live_batch(tenant, batch)
        if locked.voided_at is not None:
            raise ValidationError({"detail": "El lote está anulado: no admite salidas."})
        quantity = Decimal(str(data["quantity"]))
        left = available_quantity(locked)
        if data["kind"] == BatchMovement.Kind.SALIDA and quantity > left:
            raise ValidationError(
                {"quantity": [f"Solo quedan {left.normalize():f} {locked.unit} en el lote."]}
            )
        if data["kind"] == BatchMovement.Kind.AJUSTE and left + quantity < 0:
            raise ValidationError(
                {"quantity": ["El ajuste dejaría el saldo del lote por debajo de cero."]}
            )
        movement = BatchMovement.objects.create(
            tenant=tenant, batch=locked, created_by=user, **data
        )
        refresh_batch_status(locked)
        log_action(user, "CREATE", "BatchMovement", movement.pk)
    return movement


def ensure_movement_deletable(batch, movement):
    """Deleting a positive adjustment takes its units back out of the batch.
    Refuse it when sales or exits already used them, or the balance would go
    below zero. `batch` is the locked row and `movement` is still live."""
    from finance.ledger import available_quantity
    from production.models import BatchMovement

    if movement.kind != BatchMovement.Kind.AJUSTE or movement.quantity <= 0:
        return
    left = available_quantity(batch)
    if left - movement.quantity < 0:
        raise ValidationError(
            {
                "detail": (
                    f"No puedes eliminar este ajuste: el lote solo tiene "
                    f"{left.normalize():f} {batch.unit} y el ajuste sumó "
                    f"{movement.quantity.normalize():f}. Elimina primero la venta o la "
                    "salida que usó esas unidades."
                )
            }
        )


def ensure_batch_quantity_fits(batch, new_quantity):
    """Lowering a batch's quantity cannot leave less than its sales and exits
    already took. `batch` is the locked row, still with the stored quantity."""
    from finance.ledger import available_quantity

    if new_quantity is None:
        return
    used = Decimal(str(batch.quantity or 0)) - available_quantity(batch)
    if Decimal(str(new_quantity)) < used:
        raise ValidationError(
            {
                "quantity": [
                    f"La cantidad no puede ser menor que lo ya vendido o sacado del lote "
                    f"({used.normalize():f} {batch.unit})."
                ]
            }
        )


def delete_batch_movement(tenant, user, movement):
    with transaction.atomic():
        locked = _lock_live_batch(tenant, movement.batch)
        ensure_movement_deletable(locked, movement)
        movement.soft_delete()
        refresh_batch_status(locked)
        log_action(user, "DELETE", "BatchMovement", movement.pk)


def void_batch(tenant, user, batch, reason):
    """Mark a batch recorded by mistake as void (REST `POST .../void/`)."""
    with transaction.atomic():
        locked = _lock_live_batch(tenant, batch)
        if locked.voided_at is not None:
            raise ValidationError({"detail": "El lote ya está anulado."})
        apply_batch_void(tenant, user, locked, reason)
        locked.save(update_fields=["voided_at", "void_reason", "status", "version", "updated_at"])
        log_action(user, "UPDATE", "ProductionBatch", locked.pk)
    return locked


def apply_batch_void(tenant, user, batch, reason, *, voided_at=None):
    """Undo everything a batch recorded by mistake brought: its live sales and
    the expenses linked to it are deleted with their payments (they only exist
    because of the batch), its supplies go back to the stock and its exits stop
    counting. The record stays, marked `anulado`, for traceability
    (`supplies_used` keeps what it had consumed; nothing moves it again).

    `batch` is the locked, live, not yet voided row. The caller saves it: REST
    (`void_batch`) with `update_fields`, `/sync/` through its serializer, so an
    offline void lands with the same effects. The money records go first: their
    soft delete refreshes the batch's status from another copy of the row, and
    the final save of this one wins."""
    from django.utils import timezone

    from finance.models import Expense, Payment, Sale
    from production.models import BatchMovement

    sales = list(Sale.objects.filter(batch=batch, deleted_at__isnull=True))
    expenses = list(Expense.objects.filter(batch=batch, deleted_at__isnull=True))
    payments = Payment.objects.filter(deleted_at__isnull=True).filter(
        models.Q(sale__in=sales) | models.Q(expense__in=expenses)
    )
    for payment in payments:
        payment.soft_delete()
        log_action(user, "DELETE", "Payment", payment.pk)
    for record in [*sales, *expenses]:
        record.soft_delete()
        log_action(user, "DELETE", type(record).__name__, record.pk)
    settle_batch_supplies(tenant, user, batch, batch.supplies_used, [], deleting=True)
    for movement in BatchMovement.objects.filter(batch=batch, deleted_at__isnull=True):
        movement.soft_delete()
    batch.voided_at = voided_at or timezone.localdate()
    batch.void_reason = (reason or "").strip()[:255]
    batch.status = ProductionBatch.Status.ANULADO
    batch.version = next_version()


def resolve_import_origin(tenant, record):
    """An import row names its origin by code (the producer types `BOV-001,
    BOV-002` and `CER-003`, never an id): turn those codes into ids. A code that
    does not exist is left as it is, so the serializer reports the row.

    Import rows are historical records and do not move supply stock: any
    `supply_id` (or `unit_cost`) on `supplies_used` lines is dropped so
    editing, voiding or deleting the batch later never returns stock that never
    left the inventory.
    """
    from animals.models import Animal
    from crops.models import Crop

    if not isinstance(record, dict):
        return record
    out = dict(record)
    supplies_used = out.get("supplies_used")
    if isinstance(supplies_used, list):
        out["supplies_used"] = [
            (
                {k: v for k, v in item.items() if k not in ("supply_id", "unit_cost")}
                if isinstance(item, dict)
                else item
            )
            for item in supplies_used
        ]
    animals = out.get("animals")
    if isinstance(animals, str):
        codes = [c.strip() for c in animals.replace(";", ",").split(",") if c.strip()]
        found = {
            a.code.casefold(): str(a.pk)
            for a in Animal.objects.for_tenant(tenant).filter(
                code__in=codes, deleted_at__isnull=True
            )
        }
        out["animals"] = [found.get(c.casefold(), c) for c in codes]
    crop = out.get("crop")
    if isinstance(crop, str) and crop.strip():
        try:
            uuid.UUID(crop)
        except ValueError:
            match = (
                Crop.objects.for_tenant(tenant)
                .filter(code__iexact=crop.strip(), deleted_at__isnull=True)
                .values_list("pk", flat=True)
                .first()
            )
            out["crop"] = str(match) if match else crop
    return out
