from rest_framework import serializers

from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
)
from core.validators import validate_not_future

from .models import Crop


class CropSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # `note` es la única opcional (`status` tiene valor por defecto).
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
            "facility",
            "note",
            "version",
        ]
        read_only_fields = ["id", "version"]

    def validate_planting_date(self, value):
        return validate_not_future(value, "La fecha de siembra")

    def validate_area_hectares(self, value):
        if value <= 0:
            raise serializers.ValidationError("La superficie debe ser mayor a 0.")
        return value
