from rest_framework import serializers
from .models import ProductionBatch


class ProductionBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductionBatch
        fields = [
            'id', 'batch_code', 'date', 'product_type',
            'quantity', 'unit', 'supplies_used',
            'responsible', 'hours_worked',
        ]
        read_only_fields = ['id', 'batch_code']
