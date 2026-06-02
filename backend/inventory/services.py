from django.db.models import F, Sum
from rest_framework.exceptions import ValidationError

from core.audit import log_action
from notifications.models import Notification
from .models import Supply, Tool

VALID_SUPPLY_ORDER_FIELDS = {
    'name', '-name',
    'category', '-category',
    'quantity', '-quantity',
    'min_quantity', '-min_quantity',
    'unit_cost', '-unit_cost',
    'last_purchase', '-last_purchase',
    'supplier', '-supplier',
}


def get_supply_queryset(tenant, params):
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)

    # legacy filter
    if params.get("low_stock") == "true":
        qs = qs.filter(quantity__lt=F("min_quantity"))

    if nombre := params.get("nombre"):
        qs = qs.filter(name__icontains=nombre)

    if categoria := params.get("categoria"):
        qs = qs.filter(category=categoria)

    estado = params.get("estado")
    if estado == "ok":
        qs = qs.filter(quantity__gt=F("min_quantity"))
    elif estado == "bajo":
        qs = qs.filter(quantity__lte=F("min_quantity"), quantity__gt=0)
    elif estado == "critico":
        qs = qs.filter(quantity=0)

    if v := params.get("cantidad_min"):
        qs = qs.filter(quantity__gte=v)
    if v := params.get("cantidad_max"):
        qs = qs.filter(quantity__lte=v)

    if v := params.get("minimo_min"):
        qs = qs.filter(min_quantity__gte=v)
    if v := params.get("minimo_max"):
        qs = qs.filter(min_quantity__lte=v)

    if proveedor := params.get("proveedor"):
        qs = qs.filter(supplier__icontains=proveedor)

    if v := params.get("ultima_compra_after"):
        qs = qs.filter(last_purchase__gte=v)
    if v := params.get("ultima_compra_before"):
        qs = qs.filter(last_purchase__lte=v)

    if v := params.get("costo_min"):
        qs = qs.filter(unit_cost__gte=v)
    if v := params.get("costo_max"):
        qs = qs.filter(unit_cost__lte=v)

    ordering = params.get("ordering")
    if ordering and ordering in VALID_SUPPLY_ORDER_FIELDS:
        qs = qs.order_by(ordering)

    return qs


def get_supply_stats(tenant):
    rows = (
        Supply.objects.for_tenant(tenant)
        .values("category")
        .annotate(total=Sum("quantity"))
        .order_by("category")
    )
    categories = [r["category"] for r in rows]
    data = [float(r["total"]) for r in rows]
    return {"categories": categories, "data": data}


def get_tool_queryset(tenant):
    return Tool.objects.for_tenant(tenant).filter(deleted_at__isnull=True)


def decrease_supply_stock(tenant, supply, quantity, reason, user):
    """
    Decrease supply stock atomically. Must be called inside transaction.atomic().
    Raises ValidationError if insufficient stock.
    Returns a dict with decrease info.
    """
    locked = Supply.objects.select_for_update().get(pk=supply.pk, tenant=tenant)

    cantidad_anterior = float(locked.quantity)
    cantidad_nueva = cantidad_anterior - float(quantity)

    if cantidad_nueva < 0:
        raise ValidationError({
            "error": "Stock insuficiente",
            "available": cantidad_anterior,
            "requested": float(quantity),
        })

    locked.quantity = cantidad_nueva
    locked.save(update_fields=['quantity'])
    log_action(user, "UPDATE", "Supply", locked.pk)

    if locked.quantity <= locked.min_quantity:
        Notification.objects.create(
            tenant=tenant,
            recipient=user,
            actor=user,
            type=Notification.Type.STOCK_LOW,
            message=(
                f'Stock bajo: {locked.name} ({locked.code}) tiene '
                f'{locked.quantity} {locked.unit} (mínimo: {locked.min_quantity})'
            ),
            metadata={
                'model': 'supply',
                'id': str(locked.id),
                'name': locked.name,
                'reason': reason,
            },
        )

    return {
        'supply_id': str(locked.id),
        'supply_name': locked.name,
        'quantity_decreased': float(quantity),
        'remaining': float(locked.quantity),
    }
