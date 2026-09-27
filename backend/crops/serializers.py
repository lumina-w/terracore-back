from rest_framework import serializers

from core.fields import TenantScopedPrimaryKeyRelatedField
from core.validators import validate_not_future
from facilities.models import Facility

from .models import Crop


class CropSerializer(serializers.ModelSerializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    variety = serializers.CharField(required=False, allow_blank=True, max_length=100)
    facility = TenantScopedPrimaryKeyRelatedField(
        queryset=Facility.objects.all(),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = Crop
        fields = [
            "id",
            "code",
            "type",
            "variety",
            "area_hectares",
            "planting_date",
            "status",
            "facility",
            "note",
            "version",
        ]
        read_only_fields = ["id", "version"]

    def validate_planting_date(self, value):
        return validate_not_future(value, "La fecha de siembra")

    def validate_area_hectares(self, value):
        if value <= 0:
            raise serializers.ValidationError("La superficie debe ser mayor a 0.")
        return value
