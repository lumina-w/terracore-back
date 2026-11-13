import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from core.audit import log_action
from core.mixins import next_version
from facilities.services import resolve_facility, scope_to_permitted_facilities
from inventory.models import StockMovement, Supply

from .models import VaccineRecord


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

    Es el descuento explícito de un registro de vacunación (`supply_used` por
    `quantity_used`); el de la dosis es `discount_vaccine_dose`. El cliente no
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


def _record_ident(record):
    """Cómo nombra un movimiento de stock al registro: código, si tiene, y uuid."""
    return f"{record.code} ({record.pk})" if record.code else str(record.pk)


def _lock_supplies(tenant, supply_ids):
    """Bloquea de una vez, y en orden de id, los insumos que un registro mueve.

    Un registro puede mover dos insumos (`supply_used` y el de la dosis). Dos
    escrituras simultáneas que los tocan en orden cruzado se interbloquearían;
    con el mismo orden siempre, la segunda solo espera. Los `select_for_update`
    de cada paso encuentran después la fila ya bloqueada por esta transacción.
    """
    ids = [pk for pk in supply_ids if pk is not None]
    if ids:
        list(Supply.objects.select_for_update().filter(tenant=tenant, pk__in=ids).order_by("pk"))


def match_dose_supply(tenant, record, user):
    """El insumo del que sale la dosis de `record`, o `None` si ninguno coincide.

    Es la coincidencia que hacía el navegador: un insumo de categoría `Vacuna`
    cuyo nombre es exactamente el de la vacuna (`vaccine_name`, sin normalizar
    mayúsculas ni espacios). Se busca entre los insumos que el usuario puede
    descontar: del tenant, vivos y de una sede permitida, el mismo recorte de
    `supply_used` (`VaccineRecordSerializer.validate_supply_used`) y de un lote.
    Un usuario acotado a unas sedes nunca descuenta de otra, ni de un insumo sin
    sede.

    Si coinciden varios gana el de la sede del animal. Entre los que quedan
    empatados (varios en esa sede, o ninguno en ella) gana el de menor `code` y,
    a igual código, el de menor id: el resultado no depende del orden en que la
    base devuelva las filas. El stock no decide: si el elegido no alcanza, la
    dosis no se descuenta de otro.
    """
    qs = Supply.objects.for_tenant(tenant).filter(
        deleted_at__isnull=True,
        category=Supply.Category.VACUNA,
        name=record.vaccine_name,
    )
    candidates = list(scope_to_permitted_facilities(qs, user))
    if not candidates:
        return None
    animal_facility_id = record.animal.facility_id
    candidates.sort(key=lambda s: (s.facility_id != animal_facility_id, s.code, str(s.pk)))
    return candidates[0]


def discount_vaccine_dose(tenant, record, user, supply):
    """Descuenta de `supply` la dosis aplicada (`record.dose`) y lo deja escrito
    en el registro (`dose_supply`, `dose_quantity_used`): es lo que el borrado
    devuelve después. `supply` es el que eligió `match_dose_supply`.

    Antes lo hacía el navegador, con un `decrease-stock` aparte después de crear
    el registro: no era atómico con él, se aplicaba aunque `/sync/` rechazara el
    registro y nunca se devolvía al borrarlo. Reglas:

    - Sin insumo que coincida, o sin dosis mayor que cero, no hay nada que
      descontar: devuelve `None`.
    - Un mismo registro nunca descuenta dos veces el mismo insumo: si el que
      coincide es `supply_used`, solo vale el descuento explícito
      (`quantity_used`) y aquí no se mueve nada (`reason: "same_supply"`).
    - Sin stock suficiente la vacunación NO se bloquea: el registro se guarda,
      no se descuenta nada por la dosis (nunca un descuento parcial) y la
      respuesta lo dice (`reason: "insufficient_stock"`, con `available` y
      `requested`) para que el cliente avise. Es lo que pasaba cuando el
      descuento del navegador fallaba. `supply_used` sigue bloqueando.
    - La dosis se descuenta como número, sin convertir entre `unit` del
      registro y `unit` del insumo: el sistema no convierte unidades.
    - El movimiento es una salida "Vacuna registrada", la razón que dejaba el
      navegador, con `unit_cost` en `null` (un consumo no es un gasto nuevo) y
      una nota que nombra el registro.

    Como el consumo de `supply_used`, mueve `updated_at` del insumo y no su
    `version`. Debe correr dentro de `transaction.atomic()`, la del alta.
    Devuelve el bloque `dose_decreased` de la respuesta, o `None`.
    """
    if supply is None or record.dose is None:
        return None
    cantidad = Decimal(str(record.dose))
    if cantidad <= 0:
        return None

    info = {"supply_id": str(supply.pk), "supply_name": supply.name}
    if supply.pk == record.supply_used_id:
        return {**info, "discounted": False, "reason": "same_supply"}

    locked = (
        Supply.objects.select_for_update()
        .filter(pk=supply.pk, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        return None
    cantidad_anterior = locked.quantity
    if cantidad_anterior < cantidad:
        return {
            **info,
            "discounted": False,
            "reason": "insufficient_stock",
            "available": float(cantidad_anterior),
            "requested": float(cantidad),
            "unit": locked.unit,
        }

    cantidad_nueva = cantidad_anterior - cantidad
    locked.quantity = cantidad_nueva
    locked.save(update_fields=["quantity", "updated_at"])
    StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=cantidad,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
        nota=f"Dosis del registro de vacuna {_record_ident(record)}",
    )
    log_action(user, "UPDATE", "Supply", locked.pk)

    # `update()` y no `save()`: el registro se acaba de crear en esta misma
    # transacción, y un segundo guardado dejaría una actividad "actualizada".
    VaccineRecord.objects.filter(pk=record.pk).update(
        dose_supply=locked, dose_quantity_used=cantidad
    )
    record.dose_supply = locked
    record.dose_quantity_used = cantidad

    return {
        **info,
        "discounted": True,
        "quantity_decreased": float(cantidad),
        "remaining": float(cantidad_nueva),
        "unit": locked.unit,
    }


def discount_vaccine_stock(tenant, record, user, *, discount_dose=True):
    """Todo el stock que mueve crear `record`, en la transacción de su alta.

    Es el único camino: lo llaman el create REST y el `after_create` de
    `/sync/`. Primero el descuento explícito (`discount_vaccine_supply`:
    `supply_used` por `quantity_used`, que sin stock lanza `ValidationError` y
    el registro no se crea) y después el de la dosis (`discount_vaccine_dose`,
    que nunca bloquea). Devuelve `(supply_decreased, dose_decreased)`, cada uno
    `None` si no aplica.

    `discount_dose=False` deja fuera la dosis: es un historial importado sin
    conexión, que entra por `/sync/` como un alta más. Igual que el importe REST
    (`bulk_import`, que no pasa por aquí), no mueve el stock de hoy por una
    dosis que se aplicó en el pasado.
    """
    dose_supply = match_dose_supply(tenant, record, user) if discount_dose and record.dose else None
    _lock_supplies(tenant, [record.supply_used_id, dose_supply.pk if dose_supply else None])
    supply_info = None
    if record.supply_used_id and record.quantity_used:
        supply_info = discount_vaccine_supply(
            tenant, record.supply_used, record.quantity_used, user
        )
    dose_info = discount_vaccine_dose(tenant, record, user, dose_supply)
    return supply_info, dose_info


def _return_to_supply(tenant, record, user, supply_id, cantidad, nota):
    """Suma `cantidad` al insumo `supply_id` con un movimiento de entrada "Vacuna
    registrada". Devuelve lo devuelto, o `None` si el insumo ya fue borrado."""
    locked = (
        Supply.objects.select_for_update()
        .filter(pk=supply_id, tenant=tenant, deleted_at__isnull=True)
        .first()
    )
    if locked is None:
        return None

    cantidad_anterior = locked.quantity
    cantidad_nueva = cantidad_anterior + cantidad
    locked.quantity = cantidad_nueva
    locked.version = next_version()
    locked.save(update_fields=["quantity", "version", "updated_at"])

    StockMovement.objects.create(
        tenant=tenant,
        supply=locked,
        user=user,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=cantidad,
        cantidad_anterior=cantidad_anterior,
        cantidad_nueva=cantidad_nueva,
        reason=StockMovement.StockReason.VACUNA_REGISTRADA,
        nota=nota,
    )
    log_action(user, "UPDATE", "Supply", locked.pk)

    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_returned": float(cantidad),
        "remaining": float(cantidad_nueva),
    }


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
        returned, _dose_returned = return_vaccine_stock(tenant, locked, user)
        log_action(user, "DELETE", "VaccineRecord", locked.pk)
        locked.soft_delete()
    return returned
