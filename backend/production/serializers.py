import uuid
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from rest_framework import serializers

from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.validators import validate_not_future
from crops.models import Crop

from .models import CATEGORY_GROUPS, ProductionBatch

User = get_user_model()


class ProductionBatchSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes`; `crop` (vínculo estructural, solo lotes de
    # cultivos); `responsible` (el servidor lo fija a quien crea si no es admin);
    # `supplies_used` (un lote puede no consumir insumos).
    required_on_create = {"hours_worked": "Las horas trabajadas"}
    responsible = TenantScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(),
        required=False,
        allow_null=True,
    )
    facility = PermittedFacilityField()
    crop = TenantScopedPrimaryKeyRelatedField(
        queryset=Crop.objects.all(),
        required=False,
        allow_null=True,
    )

    # Obligatorios al crear (REST, importe y /sync/); 0 = sin costo / autoconsumo.
    # `cost` es el costo adicional del lote (mano de obra, transporte...), sin los
    # insumos, que se gastaron al entrar al stock; `sale_price` es por unidad.
    cost = RequiredOnCreateCostField(label="El costo del lote")
    sale_price = RequiredOnCreateCostField(label="El precio de venta")

    class Meta:
        model = ProductionBatch
        fields = [
            "id",
            "batch_code",
            "facility",
            "date",
            "branch",
            "product_type",
            "crop",
            "quantity",
            "unit",
            "supplies_used",
            "responsible",
            "hours_worked",
            "cost",
            "sale_price",
            "notes",
            "version",
        ]
        read_only_fields = ["id", "batch_code", "version"]

    def validate_responsible(self, user):
        if user is None:
            return user
        tenant = self.context["request"].tenant
        if user.tenant_id != tenant.id:
            raise serializers.ValidationError("El usuario no pertenece al tenant autenticado.")
        return user

    def validate_date(self, value):
        return validate_not_future(value, "La fecha del lote")

    def validate(self, data):
        crop = data.get("crop", getattr(self.instance, "crop", None))
        product_type = data.get("product_type", getattr(self.instance, "product_type", None))
        if crop is not None and product_type not in CATEGORY_GROUPS["cultivos"]:
            raise serializers.ValidationError(
                {
                    "crop": (
                        "Solo los lotes de la familia de cultivos pueden apuntar a " "un cultivo."
                    )
                }
            )
        return data

    def validate_supplies_used(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("supplies_used debe ser una lista.")
        for i, item in enumerate(value):
            if not isinstance(item, dict):
                raise serializers.ValidationError(f"El elemento {i} debe ser un objeto.")
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                raise serializers.ValidationError(
                    f'El elemento {i} debe tener "name" como texto no vacío.'
                )
            quantity = item.get("quantity")
            if (
                quantity is None
                or not isinstance(quantity, (int, float))
                or isinstance(quantity, bool)
            ):
                raise serializers.ValidationError(
                    f'El elemento {i} debe tener "quantity" como número.'
                )
            # Decimal, no float: acepta 0.5 o 1.25, con hasta 3 decimales, y rechaza
            # NaN/Infinity y los números con más precisión de la que guarda el stock.
            try:
                parsed = Decimal(str(quantity))
            except InvalidOperation:
                parsed = None
            if parsed is None or not parsed.is_finite() or parsed <= 0:
                raise serializers.ValidationError(
                    f'El elemento {i}: "quantity" debe ser mayor que cero.'
                )
            if parsed.as_tuple().exponent < -3:
                raise serializers.ValidationError(
                    f'El elemento {i}: "quantity" admite máximo 3 decimales.'
                )
            unit = item.get("unit")
            if not isinstance(unit, str) or not unit.strip():
                raise serializers.ValidationError(
                    f'El elemento {i} debe tener "unit" como texto no vacío.'
                )
            supply_id = item.get("supply_id")
            if supply_id is not None:
                try:
                    uuid.UUID(str(supply_id))
                except ValueError:
                    raise serializers.ValidationError(
                        f'El elemento {i}: "supply_id" debe ser un UUID válido.'
                    ) from None
        return value
