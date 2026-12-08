import unicodedata

from rest_framework import serializers

from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.models import Tenant
from core.validators import validate_not_future
from finance.models import Supplier
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance

DUPLICATE_SUPPLY_NAME_MSG = "Ya existe un insumo con ese nombre en esta sede."
UNKNOWN_SUPPLIER_MSG = "Elige un proveedor registrado en Finanzas."
DUPLICATE_TOOL_CODE_MSG = "Ya existe una herramienta con este código."
TOOL_NOTES_MAX = 500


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
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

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

    def validate_supplier(self, value):
        """From Profesional the supplier is one of Finanzas' active suppliers.

        Semilla has no supplier catalog, so it keeps free text. A value that
        did not change is accepted as is, so a supply saved before the catalog
        existed can still be edited.
        """
        text = (value or "").strip()
        if not text or (self.instance is not None and value == self.instance.supplier):
            return value
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) or getattr(self.instance, "tenant", None)
        if tenant is None or tenant.plan not in (Tenant.Plan.PROFESIONAL, Tenant.Plan.ENTERPRISE):
            return value
        key = _supply_name_key(text)
        names = Supplier.objects.filter(
            tenant=tenant, is_active=True, deleted_at__isnull=True
        ).values_list("name", flat=True)
        if not any(_supply_name_key(name) == key for name in names):
            raise serializers.ValidationError(UNKNOWN_SUPPLIER_MSG)
        return value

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
            "sale_date",
            "sale_unit_price",
            "sale_total",
            "sale_customer",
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
    notes = serializers.CharField(required=False, allow_blank=True, max_length=TOOL_NOTES_MAX)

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
            "exit_reason",
            "exited_at",
            "sale_value",
            "exit_note",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

    def update(self, instance, validated_data):
        from inventory.services import record_tool_maintenance_from_tool

        tool = super().update(instance, validated_data)
        if "last_maintenance" in validated_data or "maintenance_cost" in validated_data:
            tool.refresh_from_db(fields=["last_maintenance", "maintenance_cost"])
            record_tool_maintenance_from_tool(tool)
        return tool

    def validate_code(self, value):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) or getattr(self.instance, "tenant", None)
        if value and tenant is not None:
            taken = Tool.objects.filter(tenant=tenant, code=value, deleted_at__isnull=True)
            if self.instance is not None:
                taken = taken.exclude(pk=self.instance.pk)
            if taken.exists():
                raise serializers.ValidationError(DUPLICATE_TOOL_CODE_MSG)
        return value

    def validate(self, data):
        data = super().validate(data)
        reason = data.get("exit_reason", getattr(self.instance, "exit_reason", None))
        exited_at = data.get("exited_at", getattr(self.instance, "exited_at", None))
        sale_value = data.get("sale_value", getattr(self.instance, "sale_value", None))
        if reason is None:
            if any(
                data.get(field) not in (None, "")
                for field in ("exited_at", "sale_value", "exit_note")
            ):
                raise serializers.ValidationError(
                    {"exit_reason": "El motivo de salida es obligatorio."}
                )
            return data
        if exited_at is None:
            raise serializers.ValidationError({"exited_at": "La fecha de salida es obligatoria."})
        if reason == Tool.ExitReason.VENTA and sale_value is None:
            raise serializers.ValidationError({"sale_value": "El valor de venta es obligatorio."})
        if reason != Tool.ExitReason.VENTA and sale_value not in (None, 0):
            raise serializers.ValidationError({"sale_value": "Solo una venta puede tener valor."})
        return data


class ToolMaintenanceSerializer(serializers.ModelSerializer):
    tool = TenantScopedPrimaryKeyRelatedField(queryset=Tool.objects.filter(deleted_at__isnull=True))
    notes = serializers.CharField(required=False, allow_blank=True, max_length=TOOL_NOTES_MAX)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ToolMaintenance
        fields = [
            "id",
            "tool",
            "date",
            "cost",
            "notes",
            "created_by_name",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_by_name", "created_at", "version"]

    def get_created_by_name(self, obj):
        user = obj.created_by
        return (getattr(user, "full_name", None) or user.email) if user else None

    def validate_tool(self, tool):
        from facilities.services import scope_to_permitted_facilities

        user = getattr(self.context.get("request"), "user", None)
        if (
            user is not None
            and not scope_to_permitted_facilities(Tool.objects.filter(pk=tool.pk), user).exists()
        ):
            raise serializers.ValidationError("No tienes acceso a la sede de esta herramienta.")
        return tool

    def validate_date(self, value):
        return validate_not_future(value, "La fecha del mantenimiento")

    def validate_cost(self, value):
        if value < 0:
            raise serializers.ValidationError("El costo no puede ser negativo.")
        return value
