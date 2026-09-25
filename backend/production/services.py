from datetime import datetime
from decimal import Decimal

from rest_framework.exceptions import ValidationError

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


def get_consumable_supply(tenant, supply_id, user):
    """El insumo que un lote puede descontar: del tenant, vivo y de una sede
    que el usuario tiene permitida.

    Es el mismo recorte que aplica `decrease-stock` a través del queryset de
    insumos, así que registrar la producción por aquí no abre una puerta que
    ese endpoint cierra. Lanza `Supply.DoesNotExist` si no hay coincidencia.
    """
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    return scope_to_permitted_facilities(qs, user).get(pk=supply_id)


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
