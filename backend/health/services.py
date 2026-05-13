import uuid
from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import VaccineRecord


def get_filtered_vaccine_records(tenant, params) -> object:
    qs = VaccineRecord.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    today = timezone.localdate()

    if params.get("expired") == "true":
        qs = qs.filter(expires_at__lt=today)

    if params.get("due_soon") == "true":
        qs = qs.filter(
            expires_at__gte=today, expires_at__lte=today + timedelta(days=30)
        )

    if params.get("animal_id"):
        try:
            uuid.UUID(params["animal_id"])
        except ValueError:
            raise ValidationError({"animal_id": "UUID inválido."})
        qs = qs.filter(animal_id=params["animal_id"])

    return qs
