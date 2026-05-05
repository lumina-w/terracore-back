import re

from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from core.models import Tenant

from .models import EmailConfirmationToken, User
from .services import generate_tokens_for_user, send_confirmation_email

from google.auth.transport import requests
from google.oauth2 import id_token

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


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    full_name = serializers.CharField(max_length=255)

    def validate_password(self, value):
        if len(value) < 8:
            raise serializers.ValidationError("La contraseña debe tener al menos 8 caracteres.")
        if not re.search(r"[A-Za-z]", value):
            raise serializers.ValidationError("La contraseña debe contener al menos una letra.")
        if not re.search(r"\d", value):
            raise serializers.ValidationError("La contraseña debe contener al menos un número.")
        return value

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("Ya existe un usuario con ese email.")
        return value

    def create(self, validated_data):
        tenant = Tenant.objects.create(name=validated_data["full_name"])
        user = User.objects.create_user(
            email=validated_data["email"],
            password=validated_data["password"],
            full_name=validated_data["full_name"],
            tenant=tenant,
            role=User.Role.ADMIN,
            is_active=False,
        )
        token = EmailConfirmationToken.create_for_user(user)
        send_confirmation_email(user.email, token.code)
        return {"detail": "Cuenta creada. Revisa tu email para confirmar."}


class ConfirmEmailSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=6, min_length=6)

    def validate_code(self, value):
        try:
            token = EmailConfirmationToken.objects.select_related("user").get(code=value)
        except EmailConfirmationToken.DoesNotExist:
            raise serializers.ValidationError("Código inválido o expirado.")
        if not token.is_valid():
            token.delete()
            raise serializers.ValidationError("Código inválido o expirado.")
        self._token = token
        return value

    def save(self):
        token = self._token
        user = token.user
        user.is_active = True
        user.save(update_fields=["is_active"])
        token.delete()
        return generate_tokens_for_user(user)

class GoogleOAuthSerializer(serializers.Serializer):
    id_token = serializers.CharField()
    
    def validate_id_token(self, value):
        try:
            from google.auth.transport import requests
            from google.oauth2 import id_token
            
            request = requests.Request()
            idinfo = id_token.verify_oauth2_token(
                value, 
                request, 
                "664259589527-ob84g06sd5qgk54e9jsi39c913qlsucv.apps.googleusercontent.com"
            )
            self._idinfo = idinfo 
            return value
        except Exception as e:
            raise serializers.ValidationError(f"Token inválido: {str(e)}")
    
    def create(self, validated_data):
        idinfo = self._idinfo  
        email = idinfo.get('email')
        name = idinfo.get('name', '')
        
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                'username': email.split('@')[0],
                'full_name': name,
                'is_active': True,
            }
        )
        
        return generate_tokens_for_user(user)
