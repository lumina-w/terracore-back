from decimal import Decimal

from rest_framework import serializers

from core.validators import validate_not_future
from .models import Supply, Tool


class SupplySerializer(serializers.ModelSerializer):
    is_low_stock = serializers.BooleanField(read_only=True)

    class Meta:
        model = Supply
        fields = [
            "id",
            "code",
            "name",
            "category",
            "quantity",
            "min_quantity",
            "unit",
            "supplier",
            "last_purchase",
            "unit_cost",
            "nota",
            "is_low_stock",
        ]
        read_only_fields = ["id"]

    def validate_last_purchase(self, value):
        return validate_not_future(value, 'La fecha de última compra')

    def validate_quantity(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("La cantidad no puede ser negativa.")
        return value

    def validate_min_quantity(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("La cantidad mínima no puede ser negativa.")
        return value

    def validate_unit_cost(self, value):
        if value is not None and value < Decimal("0"):
            raise serializers.ValidationError("El costo unitario no puede ser negativo.")
        return value


class ToolSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tool
        fields = ["id", "code", "name", "condition", "last_maintenance", "notes"]
        read_only_fields = ["id"]
