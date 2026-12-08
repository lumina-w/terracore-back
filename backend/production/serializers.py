import uuid
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from rest_framework import serializers

from animals.models import Animal
from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.validators import validate_not_future
from crops.models import Crop
from facilities.services import ensure_facility_permitted
from production.catalog import AGRICOLA, PECUARIA, type_branch
from production.models import LEGACY_TYPES, BatchMovement, ProductionBatch
from production.services import stamp_applied_costs, validate_batch_origin

User = get_user_model()


class ProductionBatchSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes`; `crop` (vínculo estructural, solo lotes de
    # cultivos); `responsible` (el servidor lo fija a quien crea si no es admin);
    # `supplies_used` (un lote puede no consumir insumos); `area_hectares` (un lote
    # ganadero, como un ordeño, no ocupa un área).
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
    animals = TenantScopedPrimaryKeyRelatedField(
        queryset=Animal.objects.all(), many=True, required=False
    )
    branch = serializers.ChoiceField(choices=ProductionBatch.Branch.choices, required=False)
    # What is left of the batch: its quantity minus its sales and exits, plus its
    # adjustments (`finance.ledger.available_quantity`).
    available_quantity = serializers.SerializerMethodField()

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
            "name",
            "facility",
            "date",
            "branch",
            "product_type",
            "product",
            "crop",
            "animals",
            "quantity",
            "available_quantity",
            "unit",
            "area_hectares",
            "location",
            "status",
            "voided_at",
            "void_reason",
            "supplies_used",
            "responsible",
            "hours_worked",
            "cost",
            "sale_price",
            "notes",
            "created_at",
            "version",
        ]
        read_only_fields = [
            "id",
            "batch_code",
            "created_at",
            "version",
            "status",
            "voided_at",
            "void_reason",
        ]
        extra_kwargs = {
            "area_hectares": {
                "min_value": Decimal("0"),
                "error_messages": {"min_value": "El área no puede ser negativa."},
            }
        }

    def get_available_quantity(self, batch):
        from finance.ledger import available_quantity

        return available_quantity(batch)

    def to_internal_value(self, data):
        # A batch saved offline before the types were renamed still syncs: its old
        # type becomes the new one, keeping the old name as the product.
        if hasattr(data, "get") and data.get("product_type") in LEGACY_TYPES:
            new_type, product = LEGACY_TYPES[data["product_type"]]
            data = {**data, "product_type": new_type}
            if product and not data.get("product"):
                data["product"] = product
        return super().to_internal_value(data)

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
        # The branch follows the type; only `otro` lets the client choose it, and
        # without one a batch of `otro` linked to a crop is agricultural.
        fixed = type_branch(product_type)
        if fixed:
            if data.get("branch") not in (None, fixed):
                raise serializers.ValidationError(
                    {"branch": "La rama no corresponde al tipo de producción."}
                )
            if "product_type" in data or self.instance is None:
                data["branch"] = fixed
        elif self.instance is None and "branch" not in data:
            data["branch"] = AGRICOLA if crop is not None else PECUARIA
        # A closed cycle produces nothing after its closing day. Only checked when the
        # link or the date is written, so an older batch on that crop still edits.
        if crop is not None and crop.closed_at and ("crop" in data or "date" in data):
            batch_date = data.get("date", getattr(self.instance, "date", None))
            if batch_date and batch_date > crop.closed_at:
                raise serializers.ValidationError(
                    {
                        "crop": (
                            f"El cultivo {crop.code} cerró su ciclo el "
                            f"{crop.closed_at:%d/%m/%Y}: el lote no puede ser posterior."
                        )
                    }
                )
        data = validate_batch_origin(data, self.instance)
        if self.instance is None and data.get("branch") == PECUARIA:
            if not (data.get("location") or "").strip():
                raise serializers.ValidationError(
                    {"location": "La ubicación es obligatoria: es el lugar donde se produjo."}
                )
        if "supplies_used" in data:
            request = self.context.get("request")
            tenant = getattr(request, "tenant", None)
            if tenant is not None:
                data["supplies_used"] = stamp_applied_costs(
                    tenant,
                    data["supplies_used"],
                    getattr(self.instance, "supplies_used", None),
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


class BatchMovementSerializer(serializers.ModelSerializer):
    batch = TenantScopedPrimaryKeyRelatedField(queryset=ProductionBatch.objects.all())

    class Meta:
        model = BatchMovement
        fields = [
            "id",
            "batch",
            "kind",
            "reason",
            "reason_detail",
            "quantity",
            "date",
            "note",
            "created_by",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_by", "created_at", "version"]
        # An adjustment's reason is always `correccion` (set in `validate`), so
        # only an exit has to send it.
        extra_kwargs = {"reason": {"required": False}}

    def validate_date(self, value):
        return validate_not_future(value, "La fecha de la salida")

    def validate_batch(self, batch):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is not None:
            ensure_facility_permitted(user, batch.facility_id, allow_unassigned=False)
        return batch

    def validate(self, data):
        kind = data.get("kind", getattr(self.instance, "kind", None))
        reason = data.get("reason", getattr(self.instance, "reason", None))
        quantity = data.get("quantity", getattr(self.instance, "quantity", None))
        if kind == BatchMovement.Kind.SALIDA:
            if not reason:
                raise serializers.ValidationError({"reason": "Elige el motivo de la salida."})
            if reason == BatchMovement.Reason.CORRECCION:
                raise serializers.ValidationError(
                    {"reason": "Una corrección se registra como ajuste de existencias."}
                )
            if quantity is not None and quantity <= 0:
                raise serializers.ValidationError(
                    {"quantity": "La cantidad de la salida debe ser mayor que 0."}
                )
        if kind == BatchMovement.Kind.AJUSTE:
            data["reason"] = BatchMovement.Reason.CORRECCION
            if quantity == 0:
                raise serializers.ValidationError({"quantity": "El ajuste no puede ser 0."})
        detail = (data.get("reason_detail") or "").strip()
        needs_detail = kind == BatchMovement.Kind.AJUSTE or reason == BatchMovement.Reason.OTRO
        if needs_detail and not detail and self.instance is None:
            raise serializers.ValidationError({"reason_detail": "Escribe el motivo."})
        batch = data.get("batch")
        day = data.get("date")
        if batch is not None and day is not None and day < batch.date:
            raise serializers.ValidationError(
                {"date": "La salida no puede ser anterior a la fecha del lote."}
            )
        return data
