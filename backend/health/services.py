import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from animals.models import Animal
from core.audit import log_action
from core.mixins import next_version
from facilities.services import resolve_facility, scope_to_permitted_facilities
from health.models import DosisVacunacion, RegistroVacunacion, VaccineRecord
from inventory.models import StockMovement, Supply
from inventory.units import dose_to_stock


def _record_ident(record):
    """Identify an event in the stock movement history."""
    return f"{record.code} ({record.pk})" if record.code else str(record.pk)


def _lock_supplies(tenant, supply_ids):
    """Lock referenced supplies in a stable order before returning stock."""
    ids = sorted({supply_id for supply_id in supply_ids if supply_id is not None}, key=str)
    if not ids:
        return []
    return list(Supply.objects.select_for_update().filter(tenant=tenant, pk__in=ids).order_by("pk"))


def get_filtered_vaccine_records(tenant, params, user=None) -> object:
    qs = VaccineRecord.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user, field="animal__facility")
    today = timezone.localdate()

    facility = resolve_facility(tenant, params)
    is_booster_alert = params.get("expired") == "true" or params.get("due_soon") == "true"
    if facility is not None:
        if is_booster_alert:
            # Active booster alerts follow the animal's current facility.
            qs = qs.filter(animal__facility=facility)
        else:
            # Historical health records stay in the facility where they occurred,
            # falling back to the animal's facility for legacy records without facility.
            qs = qs.filter(
                Q(facility=facility) | Q(facility__isnull=True, animal__facility=facility)
            )

    if params.get("expired") == "true":
        # Vencida: la próxima dosis ya pasó y no se aplicó, de animales en el hato.
        qs = qs.filter(Animal.in_herd_q(prefix="animal__")).filter(
            expires_at__lt=today, next_dose_applied=False
        )

    if params.get("due_soon") == "true":
        # Por vencer: la próxima dosis cae de hoy a 30 días y no se ha aplicado,
        # solo de animales activos en el hato.
        qs = qs.filter(Animal.in_herd_q(prefix="animal__")).filter(
            expires_at__gte=today,
            expires_at__lte=today + timedelta(days=30),
            next_dose_applied=False,
        )

    if params.get("animal_id"):
        try:
            uuid.UUID(params["animal_id"])
        except ValueError:
            raise ValidationError({"animal_id": "UUID inválido."}) from None
        qs = qs.filter(animal_id=params["animal_id"])

    return qs


def match_dose_supply(tenant, record, user):
    """Return the live matching product supply, preferring the animal's facility."""
    name = (record.vaccine_name or "").strip()
    if not name:
        return None
    category = (
        Supply.Category.MEDICAMENTO
        if record.event_type == VaccineRecord.EventType.TRATAMIENTO
        else Supply.Category.VACUNA
    )
    qs = Supply.objects.for_tenant(tenant).filter(
        deleted_at__isnull=True,
        category=category,
        name=name,
    )
    candidates = list(scope_to_permitted_facilities(qs, user))
    if not candidates:
        return None
    animal_facility_id = record.animal.facility_id
    if animal_facility_id is not None:
        candidates = [s for s in candidates if s.facility_id == animal_facility_id]
        if not candidates:
            return None
    candidates.sort(
        key=lambda supply: (
            supply.facility_id != animal_facility_id,
            supply.code,
            str(supply.pk),
        )
    )
    return candidates[0]


def _take_stock(tenant, supply, quantity, user, field, nota=""):
    """Discount `quantity` of a live `supply` with its "Vacuna registrada" exit
    movement. Raises `ValidationError` on `field` without stock. Returns the
    locked supply and the movement."""
    # Solo un insumo vivo: un borrado suave no se descuenta ni deja movimiento.
    locked = (
        Supply.objects.select_for_update()
        .filter(pk=supply.pk, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        raise ValidationError({field: "El insumo no existe en tu inventario."})
    cantidad_anterior = locked.quantity
    cantidad_nueva = cantidad_anterior - quantity

    if cantidad_nueva < 0:
        raise ValidationError(
            {
                field: (
                    f"Stock insuficiente de '{locked.name}': tienes "
                    f"{float(cantidad_anterior)} {locked.unit} y el evento usa "
                    f"{float(quantity)} {locked.unit}."
                )
            }
        )

    locked.quantity = cantidad_nueva
    # `updated_at` para que el pull de /sync/ entregue el stock nuevo; `version`
    # no, igual que `decrease_supply_stock` (ver ahí por qué).
    locked.save(update_fields=["quantity", "updated_at"])
    movement = StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=quantity,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
        nota=nota,
    )
    log_action(user, "UPDATE", "Supply", locked.pk)
    return locked, movement


def discount_vaccine_supply(tenant, supply, quantity, user):
    """Descuenta `quantity` de `supply` (el insumo extra, `supply_used`) por una
    vacunación y deja el movimiento "Vacuna registrada".

    Debe correr dentro de `transaction.atomic()`, junto con la creación del
    registro: si no hay stock, lanza `ValidationError` sobre `quantity_used` y
    el registro tampoco se crea. Devuelve lo que la respuesta del create expone
    como `supply_decreased`.
    """
    locked, _ = _take_stock(tenant, supply, quantity, user, "quantity_used")
    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_decreased": float(quantity),
        "remaining": float(locked.quantity),
    }


def discount_dose_supply(tenant, record, user):
    """Discount the product of a vaccination or treatment (`dose_supply`) by its
    dose converted to the stock's unit (`inventory.units.dose_to_stock`), and
    keep on the record what moved: quantity, stock unit, that day's unit cost
    and the movement. The form shows that quantity read-only before saving.

    Must run inside the transaction that creates the record. Returns the
    `dose_decreased` summary, or `None` when the event has no product supply.
    """
    if getattr(record, "skip_dose_discount", False):
        return None
    if (
        record.event_type
        not in (
            VaccineRecord.EventType.VACUNACION,
            VaccineRecord.EventType.TRATAMIENTO,
        )
        or not record.dose
    ):
        return None
    if record.event_type == VaccineRecord.EventType.TRATAMIENTO:
        # The form's "Sin descuento de insumo" sends no `dose_supply`: a
        # treatment only discounts the medication the user picked, never one
        # matched by name.
        if not record.dose_supply_id:
            return None
        supply = record.dose_supply
    else:
        # Vacunación: la dosis siempre se resuelve por nombre en el servidor;
        # nunca se persiste un insumo arbitrario enviado por el cliente.
        record.dose_supply = None
        supply = match_dose_supply(tenant, record, user)
    if supply is None:
        return None
    info = {"supply_id": str(supply.pk), "supply_name": supply.name}
    if supply.pk == record.supply_used_id:
        return {**info, "discounted": False, "reason": "same_supply"}

    quantity = dose_to_stock(supply, record.dose, record.unit, field="dose")
    available = supply.quantity
    if available < quantity:
        return {
            **info,
            "discounted": False,
            "reason": "insufficient_stock",
            "available": float(available),
            "requested": float(quantity),
            "unit": supply.unit,
        }

    locked, movement = _take_stock(
        tenant,
        supply,
        quantity,
        user,
        "dose",
        nota=f"Dosis del registro de vacuna {_record_ident(record)}",
    )
    record.dose_quantity = quantity
    record.dose_supply = locked
    record.dose_quantity_used = quantity
    record.dose_supply_unit = locked.unit
    record.dose_unit_cost = locked.unit_cost
    record.dose_movement = movement
    return {
        **info,
        "discounted": True,
        "quantity_decreased": float(quantity),
        "unit": locked.unit,
        "remaining": float(locked.quantity),
    }


def link_previous_dose(tenant, record):
    """A vaccination gives the pending next dose of the same vaccine for the
    animal: the latest earlier record still waiting for it is marked applied,
    with this application's real date, and points to it. Both doses keep their
    own row in the history."""
    if record.event_type != VaccineRecord.EventType.VACUNACION or not record.vaccine_name:
        return None
    previous = (
        VaccineRecord.objects.select_for_update()
        .filter(
            tenant=tenant,
            animal_id=record.animal_id,
            event_type=VaccineRecord.EventType.VACUNACION,
            vaccine_name__iexact=record.vaccine_name,
            deleted_at__isnull=True,
            next_dose_applied=False,
            next_dose_record__isnull=True,
            expires_at__isnull=False,
            applied_at__lt=record.applied_at,
        )
        .exclude(pk=record.pk)
        .order_by("-applied_at")
        .first()
    )
    if previous is None:
        return None
    previous.next_dose_applied = True
    previous.next_dose_applied_at = timezone.localtime(record.applied_at).date()
    previous.next_dose_record = record
    previous.version = next_version()
    previous.save(
        update_fields=[
            "next_dose_applied",
            "next_dose_applied_at",
            "next_dose_record",
            "version",
            "updated_at",
        ]
    )
    return previous


def apply_status_change(record):
    """A health-status change keeps the status the animal had and gives it the
    new one."""
    if record.event_type != VaccineRecord.EventType.CAMBIO_ESTADO:
        return
    animal = Animal.objects.select_for_update().get(pk=record.animal_id)
    record.health_status_before = animal.health_status
    animal.health_status = record.health_status_after
    animal.version = next_version()
    animal.save(update_fields=["health_status", "version", "updated_at"])


def apply_health_event(tenant, record, user):
    """Everything creating a health event does besides saving the row, in the
    caller's transaction: by REST, by the /sync/ push alike. Returns
    `(supply_decreased, dose_decreased)` for the create response."""
    supply_info = None
    if record.supply_used_id and record.quantity_used:
        supply_info = discount_vaccine_supply(
            tenant, record.supply_used, record.quantity_used, user
        )
    dose_info = discount_dose_supply(tenant, record, user)
    apply_status_change(record)
    VaccineRecord.objects.filter(pk=record.pk).update(
        dose_quantity=record.dose_quantity,
        dose_quantity_used=record.dose_quantity_used,
        dose_supply=record.dose_supply,
        dose_supply_unit=record.dose_supply_unit,
        dose_unit_cost=record.dose_unit_cost,
        dose_movement=record.dose_movement,
        health_status_before=record.health_status_before,
    )
    link_previous_dose(tenant, record)
    return supply_info, dose_info


def undo_health_event(tenant, record, user):
    """What deleting a health event gives back: the product stock it used, the
    pending state of the dose it fulfilled and, if the animal still has the
    status it set, the status it had before."""
    if record.dose_supply_id and record.dose_quantity:
        locked = (
            Supply.objects.select_for_update()
            .filter(pk=record.dose_supply_id, tenant=tenant, deleted_at__isnull=True)
            .first()
        )
        if locked is not None:
            anterior = locked.quantity
            locked.quantity = anterior + record.dose_quantity
            locked.version = next_version()
            locked.save(update_fields=["quantity", "version", "updated_at"])
            ident = f"{record.code} ({record.pk})" if record.code else str(record.pk)
            StockMovement.objects.create(
                tenant=tenant,
                supply=locked,
                user=user,
                tipo=StockMovement.Tipo.ENTRADA,
                cantidad=record.dose_quantity,
                cantidad_anterior=anterior,
                cantidad_nueva=anterior + record.dose_quantity,
                reason=StockMovement.StockReason.VACUNA_REGISTRADA,
                nota=f"Devolución de la dosis por borrado del registro de vacuna {ident}",
            )
            log_action(user, "UPDATE", "Supply", locked.pk)

    previous = VaccineRecord.objects.filter(next_dose_record=record).first()
    if previous is not None:
        previous.next_dose_applied = False
        previous.next_dose_applied_at = None
        previous.next_dose_record = None
        previous.version = next_version()
        previous.save(
            update_fields=[
                "next_dose_applied",
                "next_dose_applied_at",
                "next_dose_record",
                "version",
                "updated_at",
            ]
        )

    if record.event_type == VaccineRecord.EventType.CAMBIO_ESTADO and record.health_status_before:
        animal = Animal.objects.select_for_update().get(pk=record.animal_id)
        if animal.health_status == record.health_status_after:
            animal.health_status = record.health_status_before
            animal.version = next_version()
            animal.save(update_fields=["health_status", "version", "updated_at"])


def return_vaccine_supply(tenant, record, user):
    """Devuelve al insumo lo que `discount_vaccine_supply` descontó al crear
    `record`, con un `StockMovement` de entrada que nombra el registro.

    Lo devuelto es `quantity_used` de `supply_used`, el descuento explícito; el
    registro lo guarda al crear y no cambia después. El movimiento
    lleva la razón "Vacuna registrada", la misma de la salida: filtrar el
    historial por esa razón da el consumo neto de vacunas. La nota identifica el
    registro (código, si tiene, y uuid).

    No devuelve nada (ni deja movimiento) cuando el registro no descontó:
    sin `supply_used` o sin `quantity_used` (importados, sin insumo o creados
    antes de que existiera el campo). Tampoco si el insumo ya fue borrado: ese
    stock salió del inventario con él. Si el insumo cambió de `unit` después,
    devuelve la misma cantidad sin convertir: el sistema no convierte unidades
    (cambiar la unidad no convierte el stock), así que sigue en los mismos
    términos que el stock.

    Reescribe el stock del insumo como `reverse`: sube su `version` y su
    `updated_at`. Debe correr dentro de `transaction.atomic()`. Devuelve lo
    devuelto, o `None` si no hubo nada que devolver.
    """
    if record.supply_used_id is None or not record.quantity_used:
        return None
    return _return_to_supply(
        tenant,
        record,
        user,
        record.supply_used_id,
        record.quantity_used,
        f"Devolución por borrado del registro de vacuna {_record_ident(record)}",
    )


def _return_to_supply(tenant, record, user, supply_id, quantity, note):
    """Return a recorded health-event deduction to its original live supply."""
    locked = (
        Supply.objects.select_for_update()
        .filter(pk=supply_id, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        return None

    previous = locked.quantity
    locked.quantity = previous + quantity
    locked.version = next_version()
    locked.save(update_fields=["quantity", "version", "updated_at"])
    StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=quantity,
        cantidad_anterior=previous,
        cantidad_nueva=locked.quantity,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
        nota=note,
    )
    log_action(user, "UPDATE", "Supply", locked.pk)
    return {
        "supply_id": str(locked.pk),
        "supply_name": locked.name,
        "quantity_returned": float(quantity),
        "remaining": float(locked.quantity),
    }


def return_vaccine_dose(tenant, record, user):
    """Devuelve al insumo de la dosis lo que `discount_vaccine_dose` descontó al
    crear `record` (`dose_quantity_used` de `dose_supply`), con las mismas
    reglas que `return_vaccine_supply`.

    Lo devuelto es lo que el registro guarda, no lo que diga hoy su `dose` ni su
    `vaccine_name`: editarlos no mueve el stock. Nada que devolver si la dosis
    no se descontó (ningún insumo coincidía, era el mismo `supply_used` o no
    había stock) ni en un registro anterior al campo, cuya dosis descontó el
    navegador sin dejar constancia en el registro.
    """
    if record.dose_supply_id is None or not record.dose_quantity_used:
        return None
    return _return_to_supply(
        tenant,
        record,
        user,
        record.dose_supply_id,
        record.dose_quantity_used,
        f"Devolución de la dosis por borrado del registro de vacuna {_record_ident(record)}",
    )


def return_vaccine_stock(tenant, record, user):
    """Todo lo que el borrado de `record` devuelve al inventario: el descuento
    explícito y el de la dosis. `record` es la fila bloqueada y todavía viva, en
    la transacción de su borrado: un segundo borrado la encuentra ya borrada y
    no llega aquí, así que nada se devuelve dos veces. Devuelve
    `(supply_returned, dose_returned)`.
    """
    _lock_supplies(tenant, [record.supply_used_id, record.dose_supply_id])
    return (
        return_vaccine_supply(tenant, record, user),
        return_vaccine_dose(tenant, record, user),
    )


def delete_vaccine_record(tenant, record, user):
    """Borrado suave de un registro de vacunación que devuelve a los insumos lo
    que su creación descontó (`return_vaccine_stock`: `supply_used` y la dosis),
    en una sola transacción: si algo falla, ni el registro se borra ni el stock
    se mueve.

    La fila del registro se bloquea y se vuelve a leer: de dos DELETE
    simultáneos del mismo registro, el segundo lo encuentra ya borrado y
    responde `404`, igual que un registro inexistente, sin devolver el stock
    otra vez. Devuelve lo devuelto a `supply_used`, o `None`.
    """
    with transaction.atomic():
        locked = (
            VaccineRecord.objects.select_for_update()
            .filter(pk=record.pk, tenant=tenant, deleted_at__isnull=True)
            .first()
        )
        if locked is None:
            raise NotFound("El registro de vacunación no existe o ya fue eliminado.")
        returned = return_vaccine_supply(tenant, locked, user)
        undo_health_event(tenant, locked, user)
        log_action(user, "DELETE", "VaccineRecord", locked.pk)
        locked.soft_delete()
    return returned


def get_filtered_registros_vacunacion(tenant, params):
    qs = RegistroVacunacion.objects.for_tenant(tenant).select_related("animal", "vacuna")
    if params.get("animal_id"):
        try:
            uuid.UUID(params["animal_id"])
        except ValueError:
            raise ValidationError({"animal_id": "UUID inválido."}) from None
        qs = qs.filter(animal_id=params["animal_id"])
    return qs


def get_filtered_dosis_vacunacion(tenant, params):
    qs = DosisVacunacion.objects.for_tenant(tenant).select_related("animal", "vacuna")
    if params.get("fecha_desde"):
        qs = qs.filter(fecha_programada__gte=params["fecha_desde"])
    if params.get("fecha_hasta"):
        qs = qs.filter(fecha_programada__lte=params["fecha_hasta"])
    if params.get("animal_id"):
        try:
            uuid.UUID(params["animal_id"])
        except ValueError:
            raise ValidationError({"animal_id": "UUID inválido."}) from None
        qs = qs.filter(animal_id=params["animal_id"])
    if params.get("estado"):
        qs = qs.filter(estado=params["estado"])
    return qs
