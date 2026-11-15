import unicodedata

from rest_framework import serializers

from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
)
from core.validators import validate_not_future

from .models import StockMovement, Supply, Tool

DUPLICATE_SUPPLY_NAME_MSG = "Ya existe un insumo con ese nombre en esta sede."


def _supply_name_key(value):
    text = " ".join((value or "").strip().lower().split())
    return "".join(
        ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn"
    )


class SupplySerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `code` (identificador asignado, se puede dejar vacío),
    # `nota`, y `supplier` y `last_purchase`: un insumo puede estar en la finca sin una
    # compra registrada; la compra de Finanzas trae los dos. Todo lo demás se pide al crear.
    required_on_create = {
        "quantity": "La cantidad",
        "min_quantity": "La cantidad mínima",
    }
    is_low_stock = serializers.BooleanField(read_only=True)
    facility = PermittedFacilityField()
    # Obligatorio al crear (0 = sin costo): con él se valora el stock inicial y cada
    # entrada posterior, que cuentan como gasto de insumos.
    unit_cost = RequiredOnCreateCostField(label="El costo unitario")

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
            "location",
            "last_purchase",
            "unit_cost",
            "nota",
            "content_per_unit",
            "content_unit",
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

    def validate(self, data):
        data = super().validate(data)
        content = data.get("content_per_unit", getattr(self.instance, "content_per_unit", None))
        content_unit = data.get("content_unit", getattr(self.instance, "content_unit", ""))
        if content is not None and content <= 0:
            raise serializers.ValidationError(
                {"content_per_unit": "El contenido por unidad debe ser mayor que 0."}
            )
        # The pair travels together: a number without its unit cannot convert.
        if (content is None) != (not content_unit):
            field = "content_unit" if content is not None else "content_per_unit"
            raise serializers.ValidationError(
                {field: "El contenido por unidad y su unidad van juntos."}
            )
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) or getattr(self.instance, "tenant", None)
        name = data.get("name", getattr(self.instance, "name", ""))
        facility = data.get("facility", getattr(self.instance, "facility", None))
        if (
            tenant is not None
            and name
            and facility is not None
            and ("name" in data or "facility" in data or self.instance is None)
        ):
            target_key = _supply_name_key(name)
            siblings = Supply.objects.filter(
                tenant=tenant, facility=facility, deleted_at__isnull=True
            )
            if self.instance is not None:
                siblings = siblings.exclude(pk=self.instance.pk)
            if any(
                _supply_name_key(existing) == target_key
                for existing in siblings.values_list("name", flat=True)
            ):
                raise serializers.ValidationError({"name": DUPLICATE_SUPPLY_NAME_MSG})
        return data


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
        source="supply.quantity", max_digits=12, decimal_places=3, read_only=True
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
            "unit_cost",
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


class ToolSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `code`, `notes` y `condition` (tiene valor por defecto).
    required_on_create = {"last_maintenance": "La fecha de último mantenimiento"}
    facility = PermittedFacilityField()
    # Obligatorios al crear (0 = sin costo), también por importe y por /sync/.
    purchase_cost = RequiredOnCreateCostField(label="El costo de compra")
    maintenance_cost = RequiredOnCreateCostField(label="El costo de mantenimiento")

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
