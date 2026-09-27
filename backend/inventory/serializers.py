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
            "version",
        ]
        read_only_fields = ["id", "version"]

    def get_fields(self):
        fields = super().get_fields()
        # `quantity` is write-once: it sets the initial stock on create, which
        # is recorded as an "Inventario inicial" movement. After that stock only
        # moves through adjust-stock/decrease-stock, which leave a movement. An
        # update that carries `quantity` (older clients always send it) is
        # accepted and the field ignored, never a silent overwrite of the stock.
        if self.instance is not None:
            fields["quantity"].read_only = True
        return fields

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
    # The supply the movement belongs to, so a list of movements across supplies
    # can be rendered without one request per supply. `supply_quantity` is the
    # supply's current stock, not the stock at the time of the movement (that is
    # `cantidad_nueva`).
    supply_name = serializers.CharField(source="supply.name", read_only=True)
    supply_code = serializers.CharField(source="supply.code", read_only=True)
    supply_unit = serializers.CharField(source="supply.unit", read_only=True)
    supply_quantity = serializers.DecimalField(
        source="supply.quantity", max_digits=10, decimal_places=2, read_only=True
    )

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "supply",
            "supply_name",
            "supply_code",
            "supply_unit",
            "supply_quantity",
            "tipo",
            "cantidad",
            "cantidad_anterior",
            "cantidad_nueva",
            "reason",
            "nota",
            "user_id",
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
        fields = [
            "id",
            "facility",
            "code",
            "name",
            "condition",
            "last_maintenance",
            "notes",
            "purchase_cost",
            "maintenance_cost",
            "version",
        ]
        read_only_fields = ["id", "version"]

    def validate_purchase_cost(self, value):
        if value is not None and value < Decimal("0"):
            raise serializers.ValidationError("El costo de compra no puede ser negativo.")
        return value

    def validate_maintenance_cost(self, value):
        if value is not None and value < Decimal("0"):
            raise serializers.ValidationError("El costo de mantenimiento no puede ser negativo.")
        return value
