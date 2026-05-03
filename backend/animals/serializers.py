from rest_framework import serializers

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
        ]
        read_only_fields = ["id"]
