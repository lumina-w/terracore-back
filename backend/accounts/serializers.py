from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        if user.tenant_id is None:
            raise serializers.ValidationError(
                'Usuario sin empresa asignada. Contacte al administrador.'
            )
        token = super().get_token(user)
        token['tenant_id'] = str(user.tenant_id)
        token['role'] = user.role
        return token
