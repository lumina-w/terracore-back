"""Resolución del filtro `?facility=`, compartido por listados, dashboard y finanzas."""

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError

from .models import Facility


def resolve_facility(tenant, params, key="facility"):
    """
    Devuelve la Facility del parámetro `?facility=`, o None si no viene.

    Sin parámetro la vista responde consolidado (todas las sedes), que es el
    comportamiento histórico. Con parámetro, la sede se valida contra el tenant
    del request: un id de otro tenant o inexistente es un 400, nunca un
    resultado vacío silencioso que se leería como "esta sede no tiene datos".
    """
    raw = params.get(key)
    if not raw:
        return None

    try:
        return (
            Facility.objects.for_tenant(tenant)
            .filter(deleted_at__isnull=True)
            .get(pk=raw)
        )
    except (Facility.DoesNotExist, DjangoValidationError, ValueError):
        raise ValidationError({"detail": "Sede no encontrada."}) from None
