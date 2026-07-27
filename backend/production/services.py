from datetime import datetime

from rest_framework.exceptions import ValidationError

from facilities.services import resolve_facility, scope_to_permitted_facilities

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
            raise ValidationError(
                {"product_type": f"Valor inválido. Opciones: {valid_types}."}
            )
        qs = qs.filter(product_type=params["product_type"])

    # Sin `category_group` se sigue devolviendo el consolidado de las dos
    # mitades, que es como respondía siempre. Se combina con `product_type`:
    # el que sea más estrecho manda.
    if params.get("category_group"):
        group = params["category_group"]
        if group not in CATEGORY_GROUPS:
            raise ValidationError({
                "category_group": (
                    f"Valor inválido. Opciones: {sorted(CATEGORY_GROUPS)}."
                )
            })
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
