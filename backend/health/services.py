import uuid
from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.audit import log_action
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
        qs = qs.filter(expires_at__lt=today).exclude(result=VaccineRecord.Result.EXITOSO)

    if params.get("due_soon") == "true":
        qs = qs.filter(expires_at__gte=today, expires_at__lte=today + timedelta(days=30)).exclude(
            result=VaccineRecord.Result.EXITOSO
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
    locked = Supply.objects.select_for_update().get(pk=supply.pk, tenant=tenant)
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
    locked.save(update_fields=["quantity"])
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
