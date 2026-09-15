from decimal import Decimal

from rest_framework import serializers

from core.fields import TenantScopedPrimaryKeyRelatedField
from core.validators import validate_not_future
from facilities.models import Facility

from .models import StockMovement, Supply, Tool


def _facility_field():
    return TenantScopedPrimaryKeyRelatedField(
        queryset=Facility.objects.all(),
        required=False,
        allow_null=True,
    )


class SupplySerializer(serializers.ModelSerializer):
    is_low_stock = serializers.BooleanField(read_only=True)
    facility = _facility_field()

    class Meta:
        model = Supply
        fields = [
            "id",
            "facility",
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
        return validate_not_future(value, "La fecha de última compra")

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


class StockMovementSerializer(serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()
    user_full_name = serializers.SerializerMethodField()

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "tipo",
            "cantidad",
            "cantidad_anterior",
            "cantidad_nueva",
            "reason",
            "nota",
            "user_name",
            "user_full_name",
            "created_at",
        ]
        read_only_fields = fields

    def get_user_name(self, obj):
        if obj.user:
            return getattr(obj.user, "get_full_name", lambda: None)() or obj.user.email
        return None

    def get_user_full_name(self, obj):
        if obj.user:
            return getattr(obj.user, "full_name", None) or obj.user.email
        return None


class ToolSerializer(serializers.ModelSerializer):
    facility = _facility_field()

    class Meta:
        model = Tool
        fields = ["id", "facility", "code", "name", "condition", "last_maintenance", "notes"]
        read_only_fields = ["id"]
