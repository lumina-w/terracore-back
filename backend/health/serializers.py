from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers

from core.fields import (
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.validators import validate_not_future
from facilities.services import (
    ANIMAL_FACILITY_NOT_PERMITTED_MSG,
    ensure_facility_permitted,
    scope_to_permitted_facilities,
)
from inventory.models import Supply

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

    CREATE_ONLY_FIELDS = ("supply_used", "quantity_used")

    # Opcionales a propósito: `code`, `responsible`, `next_dose_applied` (No por
    # defecto) y el par `supply_used`/`quantity_used` (solo si el tratamiento gasta
    # un insumo). `result` describe la dosis ya aplicada y se pide al crear.
    required_on_create = {"dose": "La dosis", "unit": "La unidad", "result": "El resultado"}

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
    # Obligatorio al crear (0 = sin costo), también por importe y por /sync/.
    treatment_cost = RequiredOnCreateCostField(label="El costo del tratamiento")
    notes = serializers.CharField(required=False, allow_blank=True, max_length=500)

    class Meta:
        model = VaccineRecord
        fields = [
            "id",
            "code",
            "dose",
            "unit",
            "animal",
            "vaccine_name",
            "applied_at",
            "expires_at",
            "expires_time",
            "next_dose_applied",
            "responsible",
            "result",
            "treatment_cost",
            "supply_used",
            "quantity_used",
            "notes",
            "is_expired",
            "is_due_soon",
            "version",
        ]
        read_only_fields = ["id", "version"]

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

    def validate(self, data):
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
