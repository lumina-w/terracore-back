from django.contrib.auth import get_user_model
from rest_framework import serializers

from core.fields import PermittedFacilityField, TenantScopedPrimaryKeyRelatedField
from facilities.models import Facility, Location, UserFacilityPermission

User = get_user_model()

# Un pk de otro tenant y uno inexistente son indistinguibles para
# `TenantScopedPrimaryKeyRelatedField` (no revela cuál de los dos es), así que
# comparten este mensaje.
NOT_IN_TENANT_MSG = "No pertenece a tu tenant."


class FacilitySerializer(serializers.ModelSerializer):
    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("El nombre de la sede es obligatorio.")
        return value

    def validate_address(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("La dirección de la sede es obligatoria.")
        return value

    class Meta:
        model = Facility
        fields = ["id", "name", "type", "address", "is_active", "created_at", "version"]
        read_only_fields = ["id", "created_at", "version"]
        extra_kwargs = {
            "type": {"required": True},
            "address": {"required": True},
            "is_active": {"required": True},
        }


class UserFacilityPermissionSerializer(serializers.ModelSerializer):
    # Aquí `facility` no es `PermittedFacilityField`: quien asigna accesos (admin)
    # elige entre todas las sedes del tenant, no entre las suyas.
    user = TenantScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(),
        error_messages={"does_not_exist": NOT_IN_TENANT_MSG},
    )
    facility = TenantScopedPrimaryKeyRelatedField(
        queryset=Facility.objects.all(),
        error_messages={"does_not_exist": NOT_IN_TENANT_MSG},
    )

    # El admin ve todas las sedes del tenant sin ninguna fila de permiso
    # (`permitted_facility_ids`): el cliente lo usa para mostrarlo con acceso a
    # todas en vez de pedir que se le otorgue una por una.
    user_role = serializers.CharField(source="user.role", read_only=True)
    has_all_access = serializers.SerializerMethodField()

    def get_has_all_access(self, obj):
        return obj.user.role == "admin"

    def validate_user(self, value):
        if value.role == "admin":
            raise serializers.ValidationError(
                "Los administradores ya tienen acceso a todas las sedes."
            )
        return value

    class Meta:
        model = UserFacilityPermission
        fields = ["id", "user", "facility", "role", "user_role", "has_all_access", "created_at"]
        read_only_fields = ["id", "created_at"]


class LocationSerializer(serializers.ModelSerializer):
    facility = PermittedFacilityField()

    class Meta:
        model = Location
        fields = ["id", "facility", "name", "created_at", "version"]
        read_only_fields = ["id", "created_at", "version"]

    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("El nombre de la ubicación es obligatorio.")
        return value

    def validate_facility(self, value):
        # Moving a place takes its records along, so the target must take edits.
        if self.instance is not None and value != self.instance.facility and not value.is_active:
            raise serializers.ValidationError(
                "La sede de destino está inactiva: actívala antes de mover la ubicación."
            )
        return value
