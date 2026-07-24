from rest_framework import serializers

from .models import Sede, UserSedePermission


class SedeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Sede
        fields = ["id", "nombre", "tipo", "direccion", "is_active", "created_at"]
        read_only_fields = ["id", "created_at"]


def _validate_tenant_fk(serializer, value):
    """Rechaza referencias a objetos de otro tenant.

    Falla cerrado: sin tenant en el request no hay con qué comparar, así que
    se rechaza.
    """
    tenant = getattr(serializer.context.get("request"), "tenant", None)
    if tenant is None or value.tenant_id != tenant.id:
        raise serializers.ValidationError("No pertenece a tu tenant.")
    return value


class UserSedePermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserSedePermission
        fields = ["id", "user", "sede", "role", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_user(self, value):
        return _validate_tenant_fk(self, value)

    def validate_sede(self, value):
        return _validate_tenant_fk(self, value)
