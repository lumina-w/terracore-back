from decimal import ROUND_HALF_UP, Decimal

from rest_framework import serializers

from core.fields import PermittedFacilityField, RequiredFieldsOnCreateMixin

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
_PROFESIONAL_FIELDS = {"tool_expenses"}
_ENTERPRISE_FIELDS = {"fixed_costs", "variable_costs", "loss_total", "cost_structure"}

_LEVEL_RANK = {
    FinancialStatement.PlanLevel.SEMILLA: 0,
    FinancialStatement.PlanLevel.PROFESIONAL: 1,
    FinancialStatement.PlanLevel.ENTERPRISE: 2,
}


class FinancialStatementSerializer(serializers.ModelSerializer):
    """
    Snapshot P&L de solo lectura. Poblado por el servicio de generación, nunca
    editado. Expone el subconjunto de campos del menor de dos niveles: el
    `plan_level` con que se generó la fila y el plan actual del tenant.

    - La fila manda porque una línea que no se calculó en su momento quedó en 0
      en la base: tras un upgrade, mostrarla daría un $0 que parece dato real.
      Se omite, igual que se omite para un plan que no la incluye.
    - El plan actual manda porque es el gate: tras un downgrade, las filas
      viejas no le devuelven al tenant el detalle que ya no tiene contratado.

    `facility` es el id de la sede de la fila, o `null` si es el consolidado.
    """

    class Meta:
        model = FinancialStatement
        fields = [
            "id",
            "facility",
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
            "animal_expenses",
            "crop_expenses",
            "animal_sales",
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
        tenant = getattr(self.context.get("request"), "tenant", None)
        plan_rank = _LEVEL_RANK[plan_to_level(getattr(tenant, "plan", "semilla"))]
        # Un plan_level desconocido en la fila cuenta como Semilla: falla cerrado.
        row_rank = _LEVEL_RANK.get(instance.plan_level, 0)
        rank = min(plan_rank, row_rank)
        # Herramientas solo existe desde Profesional: en Semilla el valor no aplica.
        data["tools_applicable"] = rank >= _LEVEL_RANK[FinancialStatement.PlanLevel.PROFESIONAL]
        if rank < _LEVEL_RANK[FinancialStatement.PlanLevel.PROFESIONAL]:
            data.pop("tools_value", None)
            for field in _PROFESIONAL_FIELDS | _ENTERPRISE_FIELDS:
                data.pop(field, None)
        elif rank < _LEVEL_RANK[FinancialStatement.PlanLevel.ENTERPRISE]:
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


def _subtotal(item):
    """`quantity` (3 decimales) x `unit_cost` (2) a centavos, medio hacia arriba."""
    return (item["quantity"] * item["unit_cost"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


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


class LossRecordSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `description` (el texto libre de la pérdida, su "nota")
    # y los vínculos `animal`, `batch` y `supply` (una pérdida apunta a uno o a ninguno).
    required_on_create = {"quantity": "La cantidad"}
    recorded_by_name = serializers.CharField(source="recorded_by.full_name", read_only=True)
    # Del tenant y dentro de las sedes del usuario (`PermittedFacilityField`): un
    # usuario acotado a la sede A no registra una pérdida en la B.
    facility = PermittedFacilityField()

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
            "version",
        ]
        read_only_fields = ["id", "recorded_by", "recorded_by_name", "created_at", "version"]

    def validate_animal(self, value):
        return _validate_tenant_fk(self, value)

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate_supply(self, value):
        return _validate_tenant_fk(self, value)


class SupplierSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes` e `is_active` (activo por defecto).
    required_on_create = {
        "nit": "El NIT",
        "contact_name": "El nombre de contacto",
        "phone": "El teléfono",
        "email": "El correo",
        "address": "La dirección",
    }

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
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]


class PurchaseItemSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # `supply` es opcional (se puede comprar algo que no es un insumo del inventario),
    # pero entonces la línea necesita su `description`: ver `validate`.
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

    def validate(self, attrs):
        # Una línea dice qué se compró: un insumo del inventario o, si no lo es, su
        # descripción. En el push de /sync/ (`partial`) no se exige el par entero.
        if (
            not self.root.partial
            and not attrs.get("supply")
            and not (attrs.get("description") or "").strip()
        ):
            raise serializers.ValidationError(
                {
                    "description": serializers.ErrorDetail(
                        "La descripción es obligatoria si la línea no es un insumo del inventario.",
                        code="required",
                    )
                }
            )
        return attrs


class PurchaseSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes` y `status` (pendiente por defecto).
    required_on_create = {"invoice_number": "El número de factura"}

    items = PurchaseItemSerializer(many=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    # Igual que en `LossRecordSerializer`: del tenant y dentro de las sedes del usuario.
    facility = PermittedFacilityField()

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
            "version",
        ]
        read_only_fields = ["id", "total_amount", "created_by", "version"]

    def validate_supplier(self, value):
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
            subtotal = _subtotal(item)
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
                subtotal = _subtotal(item)
                PurchaseItem.objects.create(
                    tenant=instance.tenant,
                    purchase=instance,
                    subtotal=subtotal,
                    **item,
                )
            self._sync_total(instance)
        return instance
