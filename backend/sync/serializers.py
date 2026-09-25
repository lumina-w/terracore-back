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

from animals.models import Animal
from animals.serializers import AnimalSerializer
from core.fields import TenantScopedPrimaryKeyRelatedField
from health.models import VaccineRecord
from health.serializers import VaccineRecordSerializer
from inventory.models import Supply, Tool
from inventory.serializers import SupplySerializer, ToolSerializer
from production.models import ProductionBatch
from production.serializers import ProductionBatchSerializer


def _with_fields(base_fields, *extra):
    """Campos del serializer REST más los extra, sin duplicar si REST ya los tiene."""
    return list(dict.fromkeys([*base_fields, *extra]))


class _SyncMeta:
    """Shared extra_kwargs for all sync serializers: id writable, tenant read-only."""

    extra_kwargs = {
        "id": {"read_only": False, "required": False},
    }


class AnimalSyncSerializer(serializers.ModelSerializer):
    class Meta(_SyncMeta):
        model = Animal
        fields = "__all__"
        read_only_fields = ("tenant",)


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


# ── Escritura (push) ─────────────────────────────────────────────────────────


class AnimalSyncWriteSerializer(AnimalSerializer):
    pass


class SupplySyncWriteSerializer(SupplySerializer):
    pass


class ToolSyncWriteSerializer(ToolSerializer):
    """`ToolSerializer` no expone los costos, pero el cliente los manda y el
    modelo los guarda: sin ellos un costo cargado offline se perdería."""

    class Meta(ToolSerializer.Meta):
        fields = _with_fields(ToolSerializer.Meta.fields, "purchase_cost", "maintenance_cost")


class ProductionBatchSyncWriteSerializer(ProductionBatchSerializer):
    pass


class VaccineRecordSyncWriteSerializer(VaccineRecordSerializer):
    """El serializer REST resuelve `animal` contra todos los animales y corta en
    `validate_animal`; aquí el campo ya nace acotado al tenant. Hereda el resto,
    incluido que `supply_used`/`quantity_used` solo se escriben al crear."""

    animal = TenantScopedPrimaryKeyRelatedField(queryset=Animal.objects.all())
