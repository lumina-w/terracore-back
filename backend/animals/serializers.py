from rest_framework import serializers

from core.fields import PermittedFacilityField
from core.validators import validate_not_future

from .models import Animal


class AnimalSerializer(serializers.ModelSerializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    facility = PermittedFacilityField()

    class Meta:
        model = Animal
        fields = [
            "id",
            "code",
            "name",
            "type",
            "breed",
            "birth_date",
            "weight_kg",
            "health_status",
            "location",
            "facility",
            "purchase_price",
            "note",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

    def validate_birth_date(self, value):
        return validate_not_future(value, "La fecha de nacimiento")
