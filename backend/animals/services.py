from rest_framework.exceptions import ValidationError

from .models import Animal


def get_filtered_animals(tenant, params) -> object:
    qs = Animal.objects.for_tenant(tenant)

    type_filter = params.get("type")
    if type_filter:
        valid_types = Animal.Type.values
        if type_filter not in valid_types:
            raise ValidationError({"type": f"Valor inválido. Opciones: {valid_types}."})
        qs = qs.filter(type=type_filter)

    health_filter = params.get("health_status")
    if health_filter:
        valid_statuses = Animal.HealthStatus.values
        if health_filter not in valid_statuses:
            raise ValidationError(
                {"health_status": f"Valor inválido. Opciones: {valid_statuses}."}
            )
        qs = qs.filter(health_status=health_filter)

    location_filter = params.get("location")
    if location_filter:
        valid_locations = Animal.Location.values
        if location_filter not in valid_locations:
            raise ValidationError(
                {"location": f"Valor inválido. Opciones: {valid_locations}."}
            )
        qs = qs.filter(location=location_filter)

    weight_min = params.get("weight_min")
    if weight_min:
        try:
            qs = qs.filter(weight_kg__gte=weight_min)
        except (ValueError, TypeError):
            raise ValidationError({"weight_min": "Debe ser un número válido."})

    weight_max = params.get("weight_max")
    if weight_max:
        try:
            qs = qs.filter(weight_kg__lte=weight_max)
        except (ValueError, TypeError):
            raise ValidationError({"weight_max": "Debe ser un número válido."})

    price_min = params.get("price_min")
    if price_min:
        try:
            qs = qs.filter(purchase_price__gte=price_min)
        except (ValueError, TypeError):
            raise ValidationError({"price_min": "Debe ser un número válido."})

    price_max = params.get("price_max")
    if price_max:
        try:
            qs = qs.filter(purchase_price__lte=price_max)
        except (ValueError, TypeError):
            raise ValidationError({"price_max": "Debe ser un número válido."})

    return qs
