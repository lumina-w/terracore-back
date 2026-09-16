from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers

from core.fields import TenantScopedPrimaryKeyRelatedField
from core.validators import validate_not_future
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


class VaccineRecordSerializer(serializers.ModelSerializer):
    is_expired = serializers.BooleanField(read_only=True)
    is_due_soon = serializers.BooleanField(read_only=True)
    applied_at = serializers.DateTimeField(format="%Y-%m-%dT%H:%M:%SZ")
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
        max_digits=10,
        decimal_places=2,
        write_only=True,
        required=False,
        allow_null=True,
        min_value=Decimal("0.01"),
    )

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
            "responsible",
            "result",
            "supply_used",
            "quantity_used",
            "is_expired",
            "is_due_soon",
        ]
        read_only_fields = ["id"]

    def validate_applied_at(self, value):
        return validate_not_future(value, "La fecha de aplicación")

    def validate_animal(self, animal):
        tenant = self.context["request"].tenant
        if animal.tenant_id != tenant.id:
            raise serializers.ValidationError("Animal no pertenece al tenant autenticado.")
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
