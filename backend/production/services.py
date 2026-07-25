from datetime import datetime

from rest_framework.exceptions import ValidationError

from facilities.services import resolve_facility

from .models import ProductionBatch


def get_filtered_batches(tenant, params) -> object:
    qs = ProductionBatch.objects.for_tenant(tenant).filter(deleted_at__isnull=True)

    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    if params.get("product_type"):
        valid_types = ProductionBatch.ProductType.values
        if params["product_type"] not in valid_types:
            raise ValidationError(
                {"product_type": f"Valor inválido. Opciones: {valid_types}."}
            )
        qs = qs.filter(product_type=params["product_type"])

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
