from django.contrib.auth import get_user_model
User = get_user_model()
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

_GENERIC_AUTH_ERROR = "Credenciales inválidas."


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        if user.tenant_id is None:
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR)
        token = super().get_token(user)
        token["tenant_id"] = str(user.tenant_id)
        token["role"] = user.role
        return token

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except (AuthenticationFailed, serializers.ValidationError):
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR)



class RegisterSerializer(serializers.ModelSerializer):

    password = serializers.CharField(write_only=True, min_length=8)

    password_confirm = serializers.CharField(write_only=True, min_length=8)

    

    class Meta:

        model = User

        fields = ['email', 'password', 'password_confirm', 'tenant_id']

    

    def validate(self, data):

        if data['password'] != data['password_confirm']:

            raise serializers.ValidationError("Las contraseñas no coinciden.")

        return data

    

    def create(self, validated_data):

        validated_data.pop('password_confirm')

        user = User.objects.create_user(**validated_data)

        return user

