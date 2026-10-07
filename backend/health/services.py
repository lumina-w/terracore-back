import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from core.audit import log_action
from core.mixins import next_version
from facilities.services import resolve_facility, scope_to_permitted_facilities
from inventory.models import StockMovement, Supply

from .models import DosisVacunacion, RegistroVacunacion, VaccineRecord


def get_filtered_vaccine_records(tenant, params, user=None) -> object:
    qs = VaccineRecord.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user, field="animal__facility")
    today = timezone.localdate()

    # La vacuna no tiene sede propia: se filtra por la del animal, su única
    # fuente de verdad (mismo criterio que el dashboard y el P&L).
    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(animal__facility=facility)

    if params.get("expired") == "true":
        # Vencida: la próxima dosis ya pasó y no se aplicó. `result` no cuenta.
        qs = qs.filter(expires_at__lt=today, next_dose_applied=False)

    if params.get("due_soon") == "true":
        # Por vencer: la próxima dosis cae de hoy a 30 días y no se ha aplicado.
        qs = qs.filter(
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


def discount_vaccine_supply(tenant, supply, quantity, user):
    """Descuenta `quantity` de `supply` por una vacunación y deja el movimiento.

    Es el único descuento de stock de un registro de vacunación: el cliente no
    vuelve a llamar `decrease-stock` después de crearlo. Por eso registra el
    `StockMovement` de salida con razón "Vacuna registrada", el mismo que dejaba
    esa segunda llamada, y el historial de Movimientos no pierde la fila.

    Debe correr dentro de `transaction.atomic()`, junto con la creación del
    registro: si no hay stock, lanza `ValidationError` sobre `quantity_used` y
    el registro tampoco se crea. Devuelve lo que la respuesta del create expone
    como `supply_decreased`.
    """
    # Solo un insumo vivo: un borrado suave no se descuenta ni deja movimiento.
    locked = (
        Supply.objects.select_for_update()
        .filter(pk=supply.pk, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        raise ValidationError({"supply_used": "El insumo no existe en tu inventario."})
    cantidad_anterior = locked.quantity
    cantidad_nueva = cantidad_anterior - quantity

    if cantidad_nueva < 0:
        raise ValidationError(
            {
                "quantity_used": (
                    f"Stock insuficiente de '{locked.name}': tienes "
                    f"{float(cantidad_anterior)} {locked.unit} y la vacunación usa "
                    f"{float(quantity)} {locked.unit}."
                )
            }
        )

    locked.quantity = cantidad_nueva
    # `updated_at` para que el pull de /sync/ entregue el stock nuevo; `version`
    # no, igual que `decrease_supply_stock` (ver ahí por qué).
    locked.save(update_fields=["quantity", "updated_at"])
    StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=quantity,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
    )
    log_action(user, "UPDATE", "Supply", locked.pk)

    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_decreased": float(quantity),
        "remaining": float(locked.quantity),
    }


def return_vaccine_supply(tenant, record, user):
    """Devuelve al insumo lo que `discount_vaccine_supply` descontó al crear
    `record`, con un `StockMovement` de entrada que nombra el registro.

    Lo devuelto es `quantity_used` de `supply_used`, lo único que el servidor
    descontó; el registro lo guarda al crear y no cambia después. El movimiento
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

    locked = (
        Supply.objects.select_for_update()
        .filter(pk=record.supply_used_id, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        return None

    cantidad = record.quantity_used
    cantidad_anterior = locked.quantity
    cantidad_nueva = cantidad_anterior + cantidad
    locked.quantity = cantidad_nueva
    locked.version = next_version()
    locked.save(update_fields=["quantity", "version", "updated_at"])

    ident = f"{record.code} ({record.pk})" if record.code else str(record.pk)
    StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=cantidad,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
        nota=f"Devolución por borrado del registro de vacuna {ident}",
    )
    log_action(user, "UPDATE", "Supply", locked.pk)

    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_returned": float(cantidad),
        "remaining": float(cantidad_nueva),
    }


def delete_vaccine_record(tenant, record, user):
    """Borrado suave de un registro de vacunación que devuelve al insumo lo que
    su creación descontó (`return_vaccine_supply`), en una sola transacción: si
    algo falla, ni el registro se borra ni el stock se mueve.

    La fila del registro se bloquea y se vuelve a leer: de dos DELETE
    simultáneos del mismo registro, el segundo lo encuentra ya borrado y
    responde `404`, igual que un registro inexistente, sin devolver el stock
    otra vez.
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
