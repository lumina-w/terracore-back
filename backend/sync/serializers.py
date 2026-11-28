"""Serializers de `/sync/`.

Hay dos familias y no se mezclan:

- `*SyncSerializer` (`fields = "__all__"`) solo serializa la salida: el pull y
  las copias del servidor que viajan en `conflicts`/`rejected`. No se usan para
  escribir.
- `*SyncWriteSerializer` valida lo que llega por el push. Hereda del serializer
  REST de cada app, así que aplica los mismos validadores de campo y las mismas
  FK acotadas por tenant (`TenantScopedPrimaryKeyRelatedField`) que el ViewSet.
  Solo añade los campos del modelo que el cliente offline ya mandaba y que el
  serializer REST no expone todavía, para no perder datos que `/sync/` sí
  guardaba.
"""

from rest_framework import serializers

from animals.models import Animal, format_animal_age
from animals.serializers import AnimalSerializer
from core.fields import TenantScopedPrimaryKeyRelatedField
from crops.models import Crop
from crops.serializers import CropSerializer
from facilities.models import Facility, Location
from facilities.serializers import FacilitySerializer, LocationSerializer
from finance.models import (
    Expense,
    LossRecord,
    Payment,
    Purchase,
    PurchaseItem,
    Sale,
    Supplier,
    Worker,
    WorkLog,
)
from finance.serializers import (
    ExpenseSerializer,
    LossRecordSerializer,
    PaymentSerializer,
    PurchaseItemSerializer,
    PurchaseSerializer,
    SaleSerializer,
    SupplierSerializer,
    WorkerSerializer,
    WorkLogSerializer,
)
from health.models import VaccineRecord
from health.serializers import VaccineRecordSerializer
from inventory.models import Supply, Tool, ToolMaintenance
from inventory.serializers import SupplySerializer, ToolMaintenanceSerializer, ToolSerializer
from production.models import BatchMovement, ProductionBatch
from production.serializers import BatchMovementSerializer, ProductionBatchSerializer


def _with_fields(base_fields, *extra):
    """Campos del serializer REST más los extra, sin duplicar si REST ya los tiene."""
    return list(dict.fromkeys([*base_fields, *extra]))


class _SyncMeta:
    """Shared extra_kwargs for all sync serializers: id writable, tenant read-only."""

    extra_kwargs = {
        "id": {"read_only": False, "required": False},
    }


class AnimalSyncSerializer(serializers.ModelSerializer):
    age = serializers.SerializerMethodField()

    class Meta(_SyncMeta):
        model = Animal
        fields = "__all__"
        read_only_fields = ("tenant", "age")

    def get_age(self, obj):
        return format_animal_age(obj.birth_date) or obj.age


class SupplySyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Supply
        fields = "__all__"
        read_only_fields = ("tenant",)


class ToolSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Tool
        fields = "__all__"
        read_only_fields = ("tenant",)


class ProductionBatchSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = ProductionBatch
        fields = "__all__"
        read_only_fields = ("tenant",)


class VaccineRecordSyncSerializer(serializers.ModelSerializer):
    """Lleva además las alertas que la API REST expone: sin ellas los registros
    que llegan por sync nunca aparecen como vencidos ni por vencer."""

    is_expired = serializers.BooleanField(read_only=True)
    is_due_soon = serializers.BooleanField(read_only=True)

    class Meta(_SyncMeta):
        model = VaccineRecord
        fields = "__all__"
        read_only_fields = ("tenant",)


class CropSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Crop
        fields = "__all__"
        read_only_fields = ("tenant",)


class FacilitySyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Facility
        fields = "__all__"
        read_only_fields = ("tenant",)


class SupplierSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Supplier
        fields = "__all__"
        read_only_fields = ("tenant",)


class LossRecordSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = LossRecord
        fields = "__all__"
        read_only_fields = ("tenant",)


class WorkerSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Worker
        fields = "__all__"
        read_only_fields = ("tenant",)


class ExpenseSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Expense
        fields = "__all__"
        read_only_fields = ("tenant",)


class WorkLogSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = WorkLog
        fields = "__all__"
        read_only_fields = ("tenant",)


class SaleSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Sale
        fields = "__all__"
        read_only_fields = ("tenant",)


class PaymentSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Payment
        fields = "__all__"
        read_only_fields = ("tenant",)


class PurchaseItemSyncSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseItem
        fields = ["id", "supply", "description", "quantity", "unit_cost", "subtotal"]
        read_only_fields = fields


class PurchaseSyncSerializer(serializers.ModelSerializer):
    """La compra viaja con sus líneas anidadas: `PurchaseItem` no se sincroniza
    por separado, es parte de la compra."""

    items = PurchaseItemSyncSerializer(many=True, read_only=True)

    class Meta(_SyncMeta):
        model = Purchase
        fields = "__all__"
        read_only_fields = ("tenant",)


# ── Escritura (push) ───────────────────────────────────────────────────────── ─────────────────────────────────────────────────────────


class AnimalSyncWriteSerializer(AnimalSerializer):
    pass


class SupplySyncWriteSerializer(SupplySerializer):
    pass


class ToolSyncWriteSerializer(ToolSerializer):
    """Hereda de `ToolSerializer`, que ya expone `purchase_cost` y `maintenance_cost`
    (obligatorios al crear): el costo cargado sin conexión se guarda y no se pierde."""


class ToolMaintenanceSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = ToolMaintenance
        fields = "__all__"
        read_only_fields = ("tenant",)


class ToolMaintenanceSyncWriteSerializer(ToolMaintenanceSerializer):
    pass


class ProductionBatchSyncWriteSerializer(ProductionBatchSerializer):
    """Writable `voided_at`/`void_reason`, unlike REST (which voids through
    `POST .../void/`): a void made offline arrives as an update that sets
    them, and `_settle_batch_supplies` turns it into `apply_batch_void`."""

    class Meta(ProductionBatchSerializer.Meta):
        read_only_fields = [
            f
            for f in ProductionBatchSerializer.Meta.read_only_fields
            if f not in ("voided_at", "void_reason")
        ]


class VaccineRecordSyncWriteSerializer(VaccineRecordSerializer):
    """El serializer REST resuelve `animal` contra todos los animales y corta en
    `validate_animal`; aquí el campo ya nace acotado al tenant. Hereda el resto,
    incluido que `supply_used`/`quantity_used` solo se escriben al crear.

    `skip_dose_discount` es solo de escritura y solo cuenta al crear: lo manda
    el importe de historiales hecho sin conexión, cuyas filas entran por
    `/sync/` como altas. No es un campo del modelo: se saca antes de guardar y
    viaja en la instancia hasta `_discount_vaccine_stock`, que entonces no
    descuenta la dosis (el importe REST tampoco mueve el stock de hoy)."""

    animal = TenantScopedPrimaryKeyRelatedField(queryset=Animal.objects.all())
    skip_dose_discount = serializers.BooleanField(required=False, write_only=True)

    class Meta(VaccineRecordSerializer.Meta):
        fields = [*VaccineRecordSerializer.Meta.fields, "skip_dose_discount"]

    def create(self, validated_data):
        skip = validated_data.pop("skip_dose_discount", False)
        instance = super().create(validated_data)
        instance.skip_dose_discount = skip
        return instance

    def update(self, instance, validated_data):
        validated_data.pop("skip_dose_discount", None)
        return super().update(instance, validated_data)


class CropSyncWriteSerializer(CropSerializer):
    pass


class FacilitySyncWriteSerializer(FacilitySerializer):
    pass


class SupplierSyncWriteSerializer(SupplierSerializer):
    pass


class LossRecordSyncWriteSerializer(LossRecordSerializer):
    pass


class PurchaseItemSyncWriteSerializer(PurchaseItemSerializer):
    """El cliente sin conexión genera el id de cada línea y lo conserva: el
    servidor lo respeta en vez de inventar otro, para que el siguiente pull no
    le cambie las líneas. Sin validadores de unicidad automáticos: reenviar la
    compra (un reintento) trae los mismos ids; que no choquen con líneas de
    otra compra lo comprueba `PurchaseSyncWriteSerializer.validate_items`."""

    id = serializers.UUIDField(required=False)

    class Meta(PurchaseItemSerializer.Meta):
        read_only_fields = ["subtotal"]


class PurchaseSyncWriteSerializer(PurchaseSerializer):
    items = PurchaseItemSyncWriteSerializer(many=True)

    def validate_items(self, value):
        value = super().validate_items(value)
        # El push valida con `partial=True`, que vuelve opcionales también los
        # campos de cada línea; sin cantidad ni costo no hay subtotal que calcular.
        if any("quantity" not in item or "unit_cost" not in item for item in value):
            raise serializers.ValidationError("Cada ítem requiere cantidad y costo unitario.")
        ids = [item["id"] for item in value if "id" in item]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Hay ítems repetidos en la compra.")
        taken = PurchaseItem.objects.filter(pk__in=ids)
        if self.instance is not None:
            taken = taken.exclude(purchase=self.instance)
        if taken.exists():
            raise serializers.ValidationError("Uno de los ítems no se pudo guardar.")
        return value


class WorkerSyncWriteSerializer(WorkerSerializer):
    pass


class ExpenseSyncWriteSerializer(ExpenseSerializer):
    pass


class WorkLogSyncWriteSerializer(WorkLogSerializer):
    pass


class SaleSyncWriteSerializer(SaleSerializer):
    pass


class PaymentSyncWriteSerializer(PaymentSerializer):
    pass


class BatchMovementSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = BatchMovement
        fields = "__all__"
        read_only_fields = ("tenant",)


class BatchMovementSyncWriteSerializer(BatchMovementSerializer):
    pass


class LocationSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Location
        fields = "__all__"
        read_only_fields = ("tenant",)


class LocationSyncWriteSerializer(LocationSerializer):
    pass
