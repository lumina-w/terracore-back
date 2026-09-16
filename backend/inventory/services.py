from django.db.models import F, Sum
from rest_framework.exceptions import ValidationError

from core.audit import log_action
from facilities.services import resolve_facility, scope_to_permitted_facilities

from .models import Supply, Tool

VALID_SUPPLY_ORDER_FIELDS = {
    "name",
    "-name",
    "category",
    "-category",
    "quantity",
    "-quantity",
    "min_quantity",
    "-min_quantity",
    "unit_cost",
    "-unit_cost",
    "last_purchase",
    "-last_purchase",
    "supplier",
    "-supplier",
}


def get_supply_queryset(tenant, params, user=None):
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)

    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    # legacy filter
    if params.get("low_stock") == "true":
        qs = qs.filter(quantity__lt=F("min_quantity"))

    if name := params.get("name"):
        qs = qs.filter(name__icontains=name)

    if category := params.get("category"):
        qs = qs.filter(category=category)

    status = params.get("status")
    if status == "ok":
        qs = qs.filter(quantity__gt=F("min_quantity"))
    elif status == "bajo":
        qs = qs.filter(quantity__lte=F("min_quantity"), quantity__gt=0)
    elif status == "critico":
        qs = qs.filter(quantity=0)

    if v := params.get("quantity_min"):
        qs = qs.filter(quantity__gte=v)
    if v := params.get("quantity_max"):
        qs = qs.filter(quantity__lte=v)

    if v := params.get("min_quantity_min"):
        qs = qs.filter(min_quantity__gte=v)
    if v := params.get("min_quantity_max"):
        qs = qs.filter(min_quantity__lte=v)

    if supplier := params.get("supplier"):
        qs = qs.filter(supplier__icontains=supplier)

    if v := params.get("last_purchase_after"):
        qs = qs.filter(last_purchase__gte=v)
    if v := params.get("last_purchase_before"):
        qs = qs.filter(last_purchase__lte=v)

    if v := params.get("cost_min"):
        qs = qs.filter(unit_cost__gte=v)
    if v := params.get("cost_max"):
        qs = qs.filter(unit_cost__lte=v)

    ordering = params.get("ordering")
    if ordering and ordering in VALID_SUPPLY_ORDER_FIELDS:
        qs = qs.order_by(ordering)

    return qs


def get_supply_stats(tenant, user=None):
    rows = (
        scope_to_permitted_facilities(Supply.objects.for_tenant(tenant), user)
        .values("category")
        .annotate(total=Sum("quantity"))
        .order_by("category")
    )
    categories = [r["category"] for r in rows]
    data = [float(r["total"]) for r in rows]
    return {"categories": categories, "data": data}


def get_tool_queryset(tenant, params=None, user=None):
    qs = Tool.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)
    if params is not None:
        facility = resolve_facility(tenant, params)
        if facility is not None:
            qs = qs.filter(facility=facility)
    return qs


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
        raise ValidationError(
            {
                "error": "Stock insuficiente",
                "available": cantidad_anterior,
                "requested": float(quantity),
            }
        )

    locked.quantity = cantidad_nueva
    locked.save(update_fields=["quantity"])
    log_action(user, "UPDATE", "Supply", locked.pk)

    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_decreased": float(quantity),
        "remaining": float(locked.quantity),
    }
