from rest_framework import serializers

from .models import VaccineRecord


class VaccineRecordSerializer(serializers.ModelSerializer):
    is_expired = serializers.BooleanField(read_only=True)
    is_due_soon = serializers.BooleanField(read_only=True)

    class Meta:
        model = VaccineRecord
        fields = [
            "id",
            "code",
            "dose",
            "unit",
            "animal",
            "vaccine_name",
            "applied_at",
            "expires_at",
            "responsible",
            "result",
            "is_expired",
            "is_due_soon",
        ]
        read_only_fields = ["id"]

    def validate_animal(self, animal):
        tenant = self.context["request"].tenant
        if animal.tenant_id != tenant.id:
            raise serializers.ValidationError(
                "Animal no pertenece al tenant autenticado."
            )
        return animal
