from django.db.models import F

from .models import Supply, Tool


def get_supply_queryset(tenant, params):
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    if params.get("low_stock") == "true":
        qs = qs.filter(quantity__lt=F("min_quantity"))
    return qs


def get_tool_queryset(tenant):
    return Tool.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
