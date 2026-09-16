from rest_framework import serializers

from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch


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
    class Meta(_SyncMeta):
        model = VaccineRecord
        fields = "__all__"
        read_only_fields = ("tenant",)
