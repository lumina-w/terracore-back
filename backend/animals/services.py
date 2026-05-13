from rest_framework.exceptions import ValidationError

from .models import Animal


def get_filtered_animals(tenant, params) -> object:
    qs = Animal.objects.for_tenant(tenant).filter(deleted_at__isnull=True)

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

    return qs
