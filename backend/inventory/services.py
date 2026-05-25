from django.db.models import F, Sum

from .models import Supply, Tool


def get_supply_queryset(tenant, params):
    qs = Supply.objects.for_tenant(tenant)
    if params.get("low_stock") == "true":
        qs = qs.filter(quantity__lt=F("min_quantity"))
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
    return Tool.objects.for_tenant(tenant)
