from datetime import date
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from rest_framework import serializers

from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
)
from core.validators import validate_not_future
from crops.models import Crop

CLOSE_DATE_REQUIRED = "La fecha de cierre es obligatoria cuando cierras el ciclo."
CLOSE_REASON_REQUIRED = "Indica el motivo de cierre del ciclo."
CLOSE_BEFORE_PLANTING = "La fecha de cierre no puede ser anterior a la de siembra."
LOSS_CAUSE_REQUIRED = "Indica la causa de la pérdida."
LOSS_CAUSE_ONLY_FOR_LOSS = "Solo una pérdida total tiene causa."
CLOSE_NOTE_REQUIRED = "Describe el motivo del cierre cuando eliges Otro."
PLANTING_AFTER_CLOSE = "La fecha de siembra no puede ser posterior al cierre del ciclo."
LOSSES_COVER_AREA = (
    "Las pérdidas parciales suman toda la superficie: si se perdió todo el cultivo, "
    "cierra el ciclo con el motivo Pérdida total."
)
MAX_PARTIAL_LOSSES = 100
# What a closed crop reports as its status, for the `?status=` filter and older clients.
STATUS_BY_REASON = {
    None: Crop.Status.ACTIVO,
    Crop.CloseReason.COSECHA_FINAL: Crop.Status.COSECHADO,
    Crop.CloseReason.PERDIDA_TOTAL: Crop.Status.PERDIDO,
    Crop.CloseReason.RENOVACION: Crop.Status.OTRO,
    Crop.CloseReason.OTRO: Crop.Status.OTRO,
}


def _parse_day(value, label):
    try:
        return date.fromisoformat(str(value))
    except TypeError, ValueError:
        raise serializers.ValidationError(
            f"{label}: no es una fecha válida (formato: YYYY-MM-DD)."
        ) from None


class CropSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    """Cultivo.

    **Cierre de ciclo.** Un cultivo no se borra cuando termina: se edita (`PATCH`)
    con `close_reason` (`cosecha_final` / `perdida_total` / `renovacion` / `otro`) y
    `closed_at`, que viajan juntos; `perdida_total` exige `loss_cause` y `otro`,
    `close_note`. Mandar `close_reason: null` reabre el ciclo (limpia los cuatro).
    `status` es de solo lectura: lo deriva el cierre. Lo vendido sigue en los lotes
    de producción ligados al cultivo, así que el cierre no mueve ninguna cifra.

    **Pérdidas parciales** (`partial_losses`): la lista completa de
    `{date, area_hectares, cause, note}` mientras el ciclo sigue abierto; su suma
    queda por debajo de `area_hectares`.
    """

    # `note` es la única opcional (`status` lo deriva el cierre).
    required_on_create = {
        "name": "El nombre",
        "variety": "La variedad",
        "location": "La ubicación",
    }

    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    variety = serializers.CharField(required=False, allow_blank=True, max_length=100)
    location = serializers.CharField(required=False, allow_blank=True, max_length=100)
    facility = PermittedFacilityField()
    # Obligatorios al crear (0 = sin costo), opcionales al editar un cultivo anterior
    # que los tiene en null. Cuentan como gasto "Cultivos" en el mes de `planting_date`.
    planting_cost = RequiredOnCreateCostField(label="El costo de siembra")
    maintenance_cost = RequiredOnCreateCostField(label="El costo de mantenimiento")
    close_note = serializers.CharField(required=False, allow_blank=True, max_length=500)

    class Meta:
        model = Crop
        fields = [
            "id",
            "code",
            "type",
            "name",
            "variety",
            "location",
            "area_hectares",
            "planting_date",
            "planting_cost",
            "maintenance_cost",
            "status",
            "close_reason",
            "closed_at",
            "loss_cause",
            "close_note",
            "partial_losses",
            "facility",
            "note",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "status", "created_at", "version"]

    def validate_planting_date(self, value):
        return validate_not_future(value, "La fecha de siembra")

    def validate_area_hectares(self, value):
        if value <= 0:
            raise serializers.ValidationError("La superficie debe ser mayor a 0.")
        return value

    def validate_closed_at(self, value):
        return validate_not_future(value, "La fecha de cierre")

    def validate_partial_losses(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("partial_losses debe ser una lista.")
        if len(value) > MAX_PARTIAL_LOSSES:
            raise serializers.ValidationError(
                f"Un cultivo admite hasta {MAX_PARTIAL_LOSSES} pérdidas parciales."
            )
        today = timezone.localdate()
        cleaned = []
        for i, item in enumerate(value, start=1):
            label = f"Pérdida {i}"
            if not isinstance(item, dict):
                raise serializers.ValidationError(f"{label}: debe ser un objeto.")
            day = _parse_day(item.get("date"), f"{label}, fecha")
            if day > today:
                raise serializers.ValidationError(f"{label}: la fecha no puede ser futura.")
            try:
                area = Decimal(str(item.get("area_hectares")))
            except InvalidOperation, ValueError:
                raise serializers.ValidationError(
                    f"{label}: la superficie perdida debe ser un número."
                ) from None
            if not area.is_finite() or area <= 0:
                raise serializers.ValidationError(
                    f"{label}: la superficie perdida debe ser mayor a 0."
                )
            if area != area.quantize(Decimal("0.01")):
                raise serializers.ValidationError(
                    f"{label}: la superficie perdida admite máximo 2 decimales."
                )
            cause = item.get("cause")
            if cause not in Crop.LossCause.values:
                raise serializers.ValidationError(f"{label}: {LOSS_CAUSE_REQUIRED}")
            note = str(item.get("note") or "").strip()
            if len(note) > 500:
                raise serializers.ValidationError(f"{label}: la nota admite máximo 500 caracteres.")
            cleaned.append(
                {
                    "date": day.isoformat(),
                    "area_hectares": f"{area:.2f}",
                    "cause": cause,
                    "note": note,
                }
            )
        return cleaned

    def _merged(self, attrs, name):
        if name in attrs:
            return attrs[name]
        return getattr(self.instance, name, None) if self.instance is not None else None

    def validate(self, attrs):
        attrs = super().validate(attrs)
        planting_date = self._merged(attrs, "planting_date")
        area = self._merged(attrs, "area_hectares")
        errors = {}

        # Reopening clears the four fields together, so a client that resends the
        # whole row does not leave them half set.
        if "close_reason" in attrs and attrs["close_reason"] is None:
            attrs["closed_at"] = None
            attrs["loss_cause"] = ""
            attrs["close_note"] = ""
        reason = self._merged(attrs, "close_reason")
        closed_at = self._merged(attrs, "closed_at")

        if reason is None:
            if closed_at is not None:
                errors["close_reason"] = CLOSE_REASON_REQUIRED
        else:
            # Only checked when the closure itself is written: editing the note of a
            # crop the migration closed must still save.
            touches_close = any(
                f in attrs for f in ("close_reason", "closed_at", "loss_cause", "close_note")
            )
            loss_cause = self._merged(attrs, "loss_cause") or ""
            close_note = (self._merged(attrs, "close_note") or "").strip()
            if closed_at is None:
                errors["closed_at"] = CLOSE_DATE_REQUIRED
            elif planting_date and closed_at < planting_date:
                errors["closed_at"] = CLOSE_BEFORE_PLANTING
            if touches_close:
                if reason == Crop.CloseReason.PERDIDA_TOTAL and not loss_cause:
                    errors["loss_cause"] = LOSS_CAUSE_REQUIRED
                elif reason != Crop.CloseReason.PERDIDA_TOTAL and loss_cause:
                    errors["loss_cause"] = LOSS_CAUSE_ONLY_FOR_LOSS
                if reason == Crop.CloseReason.OTRO and not close_note:
                    errors["close_note"] = CLOSE_NOTE_REQUIRED
                attrs["close_note"] = close_note

        if "planting_date" in attrs and planting_date and closed_at and planting_date > closed_at:
            errors.setdefault("planting_date", PLANTING_AFTER_CLOSE)

        losses = self._merged(attrs, "partial_losses") or []
        if ("partial_losses" in attrs or "area_hectares" in attrs) and losses:
            lost = sum((Decimal(str(x["area_hectares"])) for x in losses), Decimal("0"))
            if area is not None and lost >= area:
                errors["partial_losses"] = LOSSES_COVER_AREA
            if planting_date and any(date.fromisoformat(x["date"]) < planting_date for x in losses):
                errors.setdefault(
                    "partial_losses",
                    "Una pérdida parcial no puede ser anterior a la fecha de siembra.",
                )

        if errors:
            raise serializers.ValidationError(errors)
        attrs["status"] = STATUS_BY_REASON[reason]
        return attrs
