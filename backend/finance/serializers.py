from decimal import Decimal

from rest_framework import serializers

from .models import (
    FinancialStatement,
    LossRecord,
    LoteCost,
    Purchase,
    PurchaseItem,
    Supplier,
)
from .services import plan_to_level

# Campos que solo se exponen a partir de cierto nivel de plan.
_PROFESIONAL_FIELDS = {"supply_expenses", "production_costs", "tool_expenses"}
_ENTERPRISE_FIELDS = {"fixed_costs", "variable_costs", "loss_total", "cost_structure"}


class FinancialStatementSerializer(serializers.ModelSerializer):
    """
    Snapshot P&L de solo lectura. Poblado por el servicio de generación, nunca
    editado. Expone el subconjunto de campos según el plan del tenant que
    consulta (Semilla no ve el desglose de gastos; Profesional no ve el detalle
    Enterprise).
    """

    class Meta:
        model = FinancialStatement
        fields = [
            "id",
            "period_start",
            "period_end",
            "period_type",
            "plan_level",
            "revenue_total",
            "revenue_by_product",
            "health_expenses",
            "expenses_total",
            "net_profit",
            "inventory_value",
            "tools_value",
            "livestock_value",
            "estimated_equity",
            "supply_expenses",
            "production_costs",
            "tool_expenses",
            "fixed_costs",
            "variable_costs",
            "loss_total",
            "cost_structure",
            "is_closed",
            "generated_at",
        ]
        read_only_fields = fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None)
        plan = getattr(tenant, "plan", "semilla")
        level = plan_to_level(plan)
        if level == FinancialStatement.PlanLevel.SEMILLA:
            for field in _PROFESIONAL_FIELDS | _ENTERPRISE_FIELDS:
                data.pop(field, None)
        elif level == FinancialStatement.PlanLevel.PROFESIONAL:
            for field in _ENTERPRISE_FIELDS:
                data.pop(field, None)
        return data


class LoteCostSerializer(serializers.ModelSerializer):
    batch_code = serializers.CharField(source="batch.batch_code", read_only=True)
    product_type = serializers.CharField(source="batch.product_type", read_only=True)

    class Meta:
        model = LoteCost
        fields = [
            "id",
            "batch",
            "batch_code",
            "product_type",
            "supplies_cost",
            "labor_cost",
            "health_cost",
            "other_cost",
            "total_cost",
            "revenue",
            "margin",
            "margin_pct",
            "is_over_budget",
            "computed_at",
        ]


def _validate_tenant_fk(serializer, value):
    """Rechaza referencias a objetos de otro tenant.

    Falla cerrado: sin tenant en el request no hay con qué comparar, así que
    se rechaza. Antes se dejaba pasar, lo que convertía cualquier ruta que
    olvidara resolver el tenant en un agujero silencioso.
    """
    if value is None:
        return value
    tenant = getattr(serializer.context.get("request"), "tenant", None)
    if tenant is None or value.tenant_id != tenant.id:
        raise serializers.ValidationError("No pertenece a tu tenant.")
    return value


class LossRecordSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.CharField(source="recorded_by.full_name", read_only=True)

    class Meta:
        model = LossRecord
        fields = [
            "id",
            "cause",
            "description",
            "estimated_value",
            "occurred_at",
            "facility",
            "animal",
            "batch",
            "supply",
            "quantity",
            "recorded_by",
            "recorded_by_name",
            "created_at",
        ]
        read_only_fields = ["id", "recorded_by", "recorded_by_name", "created_at"]

    def validate_facility(self, value):
        return _validate_tenant_fk(self, value)

    def validate_animal(self, value):
        return _validate_tenant_fk(self, value)

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate_supply(self, value):
        return _validate_tenant_fk(self, value)


class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = [
            "id",
            "name",
            "nit",
            "contact_name",
            "phone",
            "email",
            "address",
            "notes",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]


class PurchaseItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseItem
        fields = [
            "id",
            "supply",
            "description",
            "quantity",
            "unit_cost",
            "subtotal",
        ]
        read_only_fields = ["id", "subtotal"]

    def validate_supply(self, value):
        return _validate_tenant_fk(self, value)


class PurchaseSerializer(serializers.ModelSerializer):
    items = PurchaseItemSerializer(many=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)

    class Meta:
        model = Purchase
        fields = [
            "id",
            "supplier",
            "supplier_name",
            "facility",
            "date",
            "invoice_number",
            "status",
            "total_amount",
            "notes",
            "created_by",
            "items",
        ]
        read_only_fields = ["id", "total_amount", "created_by"]

    def validate_supplier(self, value):
        return _validate_tenant_fk(self, value)

    def validate_facility(self, value):
        return _validate_tenant_fk(self, value)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("La compra debe tener al menos un ítem.")
        return value

    def _sync_total(self, purchase):
        total = sum((item.subtotal for item in purchase.items.all()), Decimal("0"))
        purchase.total_amount = total
        purchase.save(update_fields=["total_amount"])

    def create(self, validated_data):
        items_data = validated_data.pop("items")
        purchase = Purchase.objects.create(**validated_data)
        for item in items_data:
            subtotal = item["quantity"] * item["unit_cost"]
            PurchaseItem.objects.create(
                tenant=purchase.tenant, purchase=purchase, subtotal=subtotal, **item
            )
        self._sync_total(purchase)
        return purchase

    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if items_data is not None:
            instance.items.all().delete()
            for item in items_data:
                subtotal = item["quantity"] * item["unit_cost"]
                PurchaseItem.objects.create(
                    tenant=instance.tenant,
                    purchase=instance,
                    subtotal=subtotal,
                    **item,
                )
            self._sync_total(instance)
        return instance
