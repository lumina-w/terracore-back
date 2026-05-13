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
            "is_low_stock",
            "updated_at",
            "version",
        ]
        read_only_fields = ["id", "updated_at", "version"]

    def validate_last_purchase(self, value):
        return validate_not_future(value, 'La fecha de última compra')


class ToolSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tool
        fields = [
            "id", "code", "name", "condition", "last_maintenance", "notes",
            "updated_at", "version",
        ]
        read_only_fields = ["id", "updated_at", "version"]
