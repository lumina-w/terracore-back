from rest_framework import serializers

from core.validators import validate_not_future
from .models import Animal


class AnimalSerializer(serializers.ModelSerializer):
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
            "purchase_price",
        ]
        read_only_fields = ["id"]

    def validate_birth_date(self, value):
        return validate_not_future(value, 'La fecha de nacimiento')
