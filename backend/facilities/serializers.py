from rest_framework import serializers

from .models import Facility, UserFacilityPermission


class FacilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = Facility
        fields = ["id", "name", "type", "address", "is_active", "created_at", "version"]
        read_only_fields = ["id", "created_at", "version"]


def _validate_tenant_fk(serializer, value):
    """Rechaza referencias a objetos de otro tenant.

    Falla cerrado: sin tenant en el request no hay con qué comparar, así que
    se rechaza.
    """
    tenant = getattr(serializer.context.get("request"), "tenant", None)
    if tenant is None or value.tenant_id != tenant.id:
        raise serializers.ValidationError("No pertenece a tu tenant.")
    return value


class UserFacilityPermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserFacilityPermission
        fields = ["id", "user", "facility", "role", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_user(self, value):
        return _validate_tenant_fk(self, value)

    def validate_facility(self, value):
        return _validate_tenant_fk(self, value)
