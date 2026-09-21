from datetime import datetime

from django.db.models import Q
from rest_framework.exceptions import ValidationError

from facilities.services import resolve_facility, scope_to_permitted_facilities

from .models import Crop

ALLOWED_ORDERING = {
    "code",
    "-code",
    "type",
    "-type",
    "variety",
    "-variety",
    "area_hectares",
    "-area_hectares",
    "planting_date",
    "-planting_date",
    "status",
    "-status",
    "created_at",
    "-created_at",
}


def get_filtered_crops(tenant, params, user=None) -> object:
    qs = Crop.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)

    # ── search ────────────────────────────────────────────────────────────────
    search = params.get("search", "").strip()
    if search:
        qs = qs.filter(
            Q(code__icontains=search) | Q(variety__icontains=search) | Q(note__icontains=search)
        )

    # ── facility ──────────────────────────────────────────────────────────────
    # Sin el parámetro se devuelve el consolidado de todas las sedes, igual que
    # en Animales: un cultivo sin sede pertenece al consolidado, no a una sede.
    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    # ── type (multi-valor) ────────────────────────────────────────────────────
    types = params.getlist("type")
    if types:
        valid_types = Crop.Type.values
        invalid = [t for t in types if t not in valid_types]
        if invalid:
            raise ValidationError({"detail": f"Tipo inválido: {invalid}. Opciones: {valid_types}."})
        qs = qs.filter(type__in=types)

    # ── status (multi-valor) ──────────────────────────────────────────────────
    statuses = params.getlist("status")
    if statuses:
        valid_statuses = Crop.Status.values
        invalid = [s for s in statuses if s not in valid_statuses]
        if invalid:
            raise ValidationError(
                {"detail": f"Estado inválido: {invalid}. Opciones: {valid_statuses}."}
            )
        qs = qs.filter(status__in=statuses)

    # ── planting_date ─────────────────────────────────────────────────────────
    # El formato se valida antes de tocar la base: una fecha basura filtrada
    # directo revienta con un 500 en vez del 400 que corresponde.
    for key in ("planting_date_min", "planting_date_max"):
        if params.get(key):
            try:
                datetime.strptime(params[key], "%Y-%m-%d")
            except ValueError:
                raise ValidationError({"detail": f"{key} debe tener formato YYYY-MM-DD."}) from None

    planting_min = params.get("planting_date_min")
    if planting_min:
        qs = qs.filter(planting_date__gte=planting_min)

    planting_max = params.get("planting_date_max")
    if planting_max:
        qs = qs.filter(planting_date__lte=planting_max)

    # ── area_hectares ─────────────────────────────────────────────────────────
    area_min = params.get("area_min")
    if area_min:
        try:
            qs = qs.filter(area_hectares__gte=float(area_min))
        except (ValueError, TypeError):
            raise ValidationError({"detail": "area_min debe ser un número válido."}) from None

    area_max = params.get("area_max")
    if area_max:
        try:
            qs = qs.filter(area_hectares__lte=float(area_max))
        except (ValueError, TypeError):
            raise ValidationError({"detail": "area_max debe ser un número válido."}) from None

    # ── ordering ──────────────────────────────────────────────────────────────
    ordering = params.get("ordering")
    if ordering:
        if ordering not in ALLOWED_ORDERING:
            raise ValidationError(
                {"detail": f"Ordenamiento inválido. Opciones: {sorted(ALLOWED_ORDERING)}."}
            )
        qs = qs.order_by(ordering)

    return qs
