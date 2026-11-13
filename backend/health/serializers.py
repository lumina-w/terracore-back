from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from animals.models import Animal
from animals.serializers import DEATH_ONLY_BY_EXIT
from core.fields import (
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.validators import validate_not_future
from facilities.models import Facility
from facilities.services import (
    ANIMAL_FACILITY_NOT_PERMITTED_MSG,
    ensure_facility_permitted,
    scope_to_permitted_facilities,
)
from inventory.models import Supply
from inventory.units import dose_to_stock

from .models import DosisVacunacion, RegistroVacunacion, VaccineRecord, Vacuna

User = get_user_model()


class VacunaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vacuna
        fields = ["id", "nombre", "descripcion", "created_at"]
        read_only_fields = ["id", "created_at"]


class RegistroVacunacionSerializer(serializers.ModelSerializer):
    vacuna_nombre = serializers.CharField(source="vacuna.nombre", read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = RegistroVacunacion
        fields = [
            "id",
            "animal",
            "vacuna",
            "vacuna_nombre",
            "fecha_aplicacion",
            "lote",
            "observaciones",
            "created_at",
            "can_edit",
        ]
        read_only_fields = ["id", "vacuna_nombre", "created_at", "can_edit"]

    def get_can_edit(self, obj):
        request = self.context.get("request")
        if request and request.user.role == "admin":
            return True
        return timezone.now() - obj.created_at <= timedelta(minutes=10)

    def validate_fecha_aplicacion(self, value):
        return validate_not_future(value, "La fecha de aplicación")

    def validate_animal(self, animal):
        tenant = self.context["request"].tenant
        if animal.tenant_id != tenant.id:
            raise serializers.ValidationError("Animal no pertenece al tenant autenticado.")
        return animal

    def validate_vacuna(self, vacuna):
        tenant = self.context["request"].tenant
        if vacuna.tenant_id != tenant.id:
            raise serializers.ValidationError("Vacuna no pertenece al tenant autenticado.")
        return vacuna


class DosisVacunacionSerializer(serializers.ModelSerializer):
    vacuna_nombre = serializers.CharField(source="vacuna.nombre", read_only=True)

    class Meta:
        model = DosisVacunacion
        fields = [
            "id",
            "animal",
            "vacuna",
            "vacuna_nombre",
            "fecha_programada",
            "tipo_dosis",
            "estado",
            "created_at",
        ]
        read_only_fields = ["id", "vacuna_nombre", "created_at"]

    def validate_animal(self, animal):
        tenant = self.context["request"].tenant
        if animal.tenant_id != tenant.id:
            raise serializers.ValidationError("Animal no pertenece al tenant autenticado.")
        return animal

    def validate_vacuna(self, vacuna):
        tenant = self.context["request"].tenant
        if vacuna.tenant_id != tenant.id:
            raise serializers.ValidationError("Vacuna no pertenece al tenant autenticado.")
        return vacuna


class YesNoBooleanField(serializers.BooleanField):
    """Booleano que también lee "Sí" / "No" (la forma de un CSV o un Excel hecho a
    mano), sin distinguir mayúsculas ni tildes. Una celda vacía es `False`."""

    _TRUE = {"si", "sí", "s", "yes", "y", "true", "1", "verdadero"}
    _FALSE = {"no", "n", "false", "0", "falso", ""}

    def to_internal_value(self, data):
        if isinstance(data, str):
            text = data.strip().lower()
            if text in self._TRUE:
                return True
            if text in self._FALSE:
                return False
            self.fail("invalid", input=data)
        return super().to_internal_value(data)


class VaccineRecordSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    """Registro de vacunación.

    `applied_at` sale en ISO 8601 con el offset real de la zona del proyecto
    (`2026-09-20T08:30:00-05:00`), igual que en `/sync/`: DRF convierte a
    `TIME_ZONE` y escribe el offset. Un formato fijo con `Z` presentaba la hora
    de Bogotá como si fuera UTC.

    `supply_used` y `quantity_used` se fijan al crear, que es cuando se descuenta
    el stock (`health.services.discount_vaccine_supply`). En PUT/PATCH son de
    solo lectura: se ignoran si llegan, porque cambiarlos no mueve el stock y el
    registro dejaría de decir lo que se descontó.
    """

    CREATE_ONLY_FIELDS = ("supply_used", "quantity_used", "dose_supply", "event_type")

    # What each event type asks for on create, besides the animal, the date and
    # the extra cost (`treatment_cost`, 0 = none). Optional on purpose: `code`,
    # `responsible`, `applied_by`, `batch_lot`, the next dose, the product supply
    # and the extra `supply_used`/`quantity_used` pair.
    REQUIRED_BY_TYPE = {
        VaccineRecord.EventType.VACUNACION: {
            "vaccine_name": "La vacuna",
            "dose": "La dosis",
            "unit": "La unidad",
            "result": "El resultado",
        },
        VaccineRecord.EventType.TRATAMIENTO: {
            "vaccine_name": "El medicamento",
            "dose": "La dosis",
            "unit": "La unidad",
            "result": "El resultado",
        },
        VaccineRecord.EventType.REVISION: {"findings": "Los hallazgos"},
        VaccineRecord.EventType.CAMBIO_ESTADO: {"health_status_after": "El estado nuevo"},
    }

    @property
    def required_on_create(self):
        if isinstance(self.instance, VaccineRecord):
            event_type = self.instance.event_type
        else:
            data = getattr(self, "initial_data", None) or {}
            event_type = (data.get("event_type") if hasattr(data, "get") else None) or (
                VaccineRecord.EventType.VACUNACION
            )
        return self.REQUIRED_BY_TYPE.get(event_type, {})

    next_dose_applied = YesNoBooleanField(required=False)
    dose = serializers.DecimalField(
        max_digits=7,
        decimal_places=3,
        required=False,
        allow_null=True,
        error_messages={"max_decimal_places": "Usa máximo 3 decimales."},
    )

    is_expired = serializers.BooleanField(read_only=True)
    is_due_soon = serializers.BooleanField(read_only=True)
    responsible = TenantScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(),
        required=False,
        allow_null=True,
    )
    supply_used = TenantScopedPrimaryKeyRelatedField(
        queryset=Supply.objects.all(),
        required=False,
        allow_null=True,
    )
    quantity_used = serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        required=False,
        allow_null=True,
        min_value=Decimal("0.001"),
    )
    # Extra cost (labour, transport). Obligatorio al crear (0 = sin costo), también
    # por importe y por /sync/. The product consumed is costed apart.
    treatment_cost = RequiredOnCreateCostField(label="El costo extra")
    notes = serializers.CharField(required=False, allow_blank=True, max_length=500)
    applied_by = TenantScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    dose_supply = TenantScopedPrimaryKeyRelatedField(
        queryset=Supply.objects.all(), required=False, allow_null=True
    )
    facility = TenantScopedPrimaryKeyRelatedField(
        queryset=Facility.objects.all(), required=False, allow_null=True
    )
    location = serializers.CharField(required=False, allow_blank=True, max_length=255)
    expires_at = serializers.DateField(required=False, allow_null=True)
    product_cost = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True, allow_null=True
    )
    total_cost = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = VaccineRecord
        fields = [
            "id",
            "code",
            "event_type",
            "dose",
            "unit",
            "animal",
            "vaccine_name",
            "applied_at",
            "facility",
            "location",
            "expires_at",
            "expires_time",
            "next_dose_applied",
            "next_dose_applied_at",
            "next_dose_record",
            "responsible",
            "applied_by",
            "batch_lot",
            "result",
            "treatment_cost",
            "supply_used",
            "quantity_used",
            "dose_supply",
            "dose_quantity",
            "dose_supply_unit",
            "dose_unit_cost",
            "dose_movement",
            "product_cost",
            "total_cost",
            "findings",
            "health_status_before",
            "health_status_after",
            "notes",
            "is_expired",
            "is_due_soon",
            "version",
        ]
        read_only_fields = [
            "id",
            "version",
            "next_dose_applied_at",
            "next_dose_record",
            "dose_quantity",
            "dose_supply_unit",
            "dose_unit_cost",
            "dose_movement",
            "health_status_before",
        ]

    def get_fields(self):
        fields = super().get_fields()
        # Un registro que ya existe no cambia de insumo ni de cantidad (ver docstring).
        if isinstance(self.instance, VaccineRecord):
            for name in self.CREATE_ONLY_FIELDS:
                fields[name].read_only = True
        return fields

    def validate_applied_at(self, value):
        # La dosis ya está aplicada: hoy vale, mañana no. Se compara por fecha local
        # (America/Bogota), no por instante: una hora de hoy más tarde que la actual
        # no es "futura".
        if timezone.localtime(value).date() > timezone.localdate():
            raise serializers.ValidationError(
                "La fecha de aplicación no puede ser una fecha futura."
            )
        return value

    def validate_result(self, value):
        # `result` solo describe la dosis ya aplicada: exitoso o reacción adversa.
        # `pendiente` queda legible en los registros anteriores, y un update que lo
        # deja como está se admite, pero un registro nuevo no puede traerlo.
        if value == VaccineRecord.Result.PENDIENTE and (
            self.instance is None or self.instance.result != VaccineRecord.Result.PENDIENTE
        ):
            raise serializers.ValidationError(
                "El resultado de una dosis aplicada es exitoso o reacción adversa."
            )
        return value

    def validate_animal(self, animal):
        request = self.context["request"]
        if animal.tenant_id != request.tenant.id:
            raise serializers.ValidationError("Animal no pertenece al tenant autenticado.")
        # La vacuna no tiene sede propia: hereda la de su animal (`animal__facility`),
        # así que registrarla contra un animal de otra sede es escribir en esa sede.
        # Un animal sin sede es del consolidado, que un usuario acotado no ve.
        ensure_facility_permitted(
            getattr(request, "user", None),
            animal.facility_id,
            ANIMAL_FACILITY_NOT_PERMITTED_MSG,
            allow_unassigned=False,
        )
        return animal

    def validate_responsible(self, user):
        if user is None:
            return user
        tenant = self.context["request"].tenant
        if user.tenant_id != tenant.id:
            raise serializers.ValidationError("El usuario no pertenece al tenant autenticado.")
        return user

    def validate_supply_used(self, supply):
        if supply is None:
            return supply
        tenant = self.context["request"].tenant
        if supply.tenant_id != tenant.id:
            raise serializers.ValidationError("Insumo no pertenece al tenant autenticado.")
        # Solo un insumo vivo y de una sede permitida: el mismo recorte que usa un
        # lote (`production.services.get_consumable_supply`). Sin él, un usuario
        # acotado descontaba stock de otra sede, sin sede o de un insumo borrado.
        # Corre por REST y por /sync/ (su serializer hereda de este).
        qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
        qs = scope_to_permitted_facilities(qs, getattr(self.context["request"], "user", None))
        if not qs.filter(pk=supply.pk).exists():
            raise serializers.ValidationError("El insumo no existe en tu inventario.")
        return supply

    def validate_applied_by(self, user):
        return self.validate_responsible(user)

    def validate_dose_supply(self, supply):
        if supply is None:
            return supply
        return self.validate_supply_used(supply)

    def validate_health_status_after(self, value):
        if value == Animal.HealthStatus.FALLECIDO:
            raise serializers.ValidationError(DEATH_ONLY_BY_EXIT)
        return value

    def _validate_location(self, data):
        """Facility and location are where the animal was on the event's date,
        from its location history. Left empty, they are filled from it; sent,
        they have to match it (so the location belongs to that facility)."""
        animal = data.get("animal") or getattr(self.instance, "animal", None)
        applied_at = data.get("applied_at") or getattr(self.instance, "applied_at", None)
        if animal is None or applied_at is None:
            return
        touched = self.instance is None or any(
            k in data for k in ("animal", "applied_at", "facility", "location")
        )
        if not touched:
            return
        day = timezone.localtime(applied_at).date()
        facility_id, location = animal.location_on(day)
        sent_facility = data.get("facility")
        sent_location = (data.get("location") or "").strip()
        if sent_facility is not None and sent_facility.pk != facility_id:
            where = Facility.objects.filter(pk=facility_id).values_list("name", flat=True).first()
            raise serializers.ValidationError(
                {
                    "facility": f"El {day:%Y-%m-%d} el animal estaba en la sede {where or 'sin sede'}."
                }
            )
        if sent_location and sent_location.casefold() != (location or "").strip().casefold():
            raise serializers.ValidationError(
                {
                    "location": f"El {day:%Y-%m-%d} el animal estaba en la ubicación {location or '-'}."
                }
            )
        data["facility_id"] = facility_id
        data.pop("facility", None)
        data["location"] = location

    def validate(self, data):
        event_type = data.get("event_type") or getattr(
            self.instance, "event_type", VaccineRecord.EventType.VACUNACION
        )
        if event_type == VaccineRecord.EventType.CAMBIO_ESTADO and self.instance is None:
            animal = data.get("animal")
            after = data.get("health_status_after")
            if animal is not None and after and animal.health_status == after:
                raise serializers.ValidationError(
                    {"health_status_after": "El animal ya tiene ese estado de salud."}
                )
        if data.get("dose_supply") and event_type not in (
            VaccineRecord.EventType.VACUNACION,
            VaccineRecord.EventType.TRATAMIENTO,
        ):
            raise serializers.ValidationError(
                {"dose_supply": "Solo una vacunación o un tratamiento descuentan producto."}
            )
        dose_supply = data.get("dose_supply")
        if dose_supply is not None and data.get("dose"):
            # Same conversion the create applies, so a dose that cannot be
            # discounted is a 400 on the form, not a failure after saving.
            try:
                dose_to_stock(dose_supply, data["dose"], data.get("unit", ""), field="dose")
            except ValidationError as exc:
                raise serializers.ValidationError(exc.detail) from None
        self._validate_location(data)
        supply_used = data.get("supply_used")
        quantity_used = data.get("quantity_used")
        if supply_used and not quantity_used:
            raise serializers.ValidationError(
                {"quantity_used": "Requerido cuando se especifica supply_used."}
            )
        if quantity_used and not supply_used:
            raise serializers.ValidationError(
                {"supply_used": "Requerido cuando se especifica quantity_used."}
            )
        return data
