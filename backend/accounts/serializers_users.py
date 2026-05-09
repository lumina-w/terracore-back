from rest_framework import serializers

from core.validators import validate_not_future
from .models import User


class UserListSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'code', 'full_name', 'email', 'role',
                  'phone', 'job_title', 'cargo', 'documento', 'direccion',
                  'is_active', 'date_joined', 'last_login']
        read_only_fields = ['id', 'code', 'last_login']

    def validate_date_joined(self, value):
        return validate_not_future(value, 'La fecha de ingreso')


class UserCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['full_name', 'email', 'role', 'phone', 'job_title']

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("Ya existe un usuario con este correo.")
        return value


class UserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['full_name', 'email', 'role', 'phone', 'job_title', 'is_active']


class MeSerializer(serializers.ModelSerializer):
    tenant_name = serializers.SerializerMethodField()
    farm_name = serializers.SerializerMethodField()
    avatar = serializers.ImageField(required=False, allow_null=True)

    def get_tenant_name(self, obj):
        return obj.tenant.name if obj.tenant else ''

    def get_farm_name(self, obj):
        return obj.tenant.name if obj.tenant else ''

    class Meta:
        model = User
        fields = ['id', 'code', 'full_name', 'email', 'role',
                  'phone', 'job_title', 'cargo', 'documento', 'direccion',
                  'avatar', 'is_active', 'date_joined', 'last_login', 'tenant_name', 'farm_name']
        read_only_fields = ['id', 'code', 'role', 'is_active', 'date_joined', 'last_login']
