import uuid
from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from facilities.services import resolve_facility, scope_to_permitted_facilities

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
