import json
import re
import urllib.error
import urllib.parse
import urllib.request

from decouple import config
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from core.models import Tenant

from .models import EmailConfirmationToken, PasswordResetToken, User
from .services import generate_tokens_for_user, send_confirmation_email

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
    license_code = serializers.CharField(required=False, allow_blank=True, write_only=True)

    def validate_password(self, value):
        if len(value) < 10:
            raise serializers.ValidationError(
                "La contraseña debe tener al menos 10 caracteres."
            )
        if not re.search(r'[A-Z]', value):
            raise serializers.ValidationError(
                "La contraseña debe contener al menos una mayúscula."
            )
        if not re.search(r'[a-z]', value):
            raise serializers.ValidationError(
                "La contraseña debe contener al menos una minúscula."
            )
        if not re.search(r'[^A-Za-z0-9]', value):
            raise serializers.ValidationError(
                "La contraseña debe contener al menos un carácter especial."
            )
        return value

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("Ya existe un usuario con ese email.")
        return value

    def create(self, validated_data):
        from billing.models import LicenseCode
        from django.utils import timezone
        from datetime import timedelta

        code_str = validated_data.pop('license_code', '').strip().upper()
        tenant = Tenant.objects.create(name=validated_data["full_name"])

        if code_str:
            try:
                license = LicenseCode.objects.get(code=code_str, is_used=False)
                tenant.plan = license.plan
                tenant.trial_ends_at = None
                tenant.save()
                license.is_used = True
                license.used_by = tenant
                license.used_at = timezone.now()
                license.save()
            except LicenseCode.DoesNotExist:
                tenant.delete()
                raise serializers.ValidationError(
                    {'license_code': 'Código de licencia inválido o ya utilizado.'}
                )
        else:
            tenant.plan = 'semilla'
            tenant.trial_ends_at = timezone.now() + timedelta(days=30)
            tenant.save()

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


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        token_str = attrs.get("token", "").strip()
        if not token_str:
            raise serializers.ValidationError({"token": "Token requerido."})

        try:
            reset_token = PasswordResetToken.objects.select_related("user").get(token=token_str)
        except PasswordResetToken.DoesNotExist:
            raise serializers.ValidationError({"token": "Invalid or expired token."})

        if not reset_token.is_valid():
            raise serializers.ValidationError({"token": "Invalid or expired token."})

        try:
            validate_password(attrs["new_password"], user=reset_token.user)
        except DjangoValidationError as e:
            raise serializers.ValidationError({"new_password": list(e.messages)})

        attrs["_reset_token"] = reset_token
        return attrs


class GoogleOAuthSerializer(serializers.Serializer):
    id_token = serializers.CharField()

    def validate_id_token(self, value):
        params = urllib.parse.urlencode({"id_token": value})
        url = f"https://oauth2.googleapis.com/tokeninfo?{params}"
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError:
            raise serializers.ValidationError("Token de Google inválido.")
        except Exception:
            raise serializers.ValidationError("No se pudo verificar el token de Google.")

        client_id = config("GOOGLE_CLIENT_ID", default="")
        if client_id and payload.get("aud") != client_id:
            raise serializers.ValidationError("Token de Google inválido.")

        if not payload.get("email"):
            raise serializers.ValidationError("No se pudo obtener el email de Google.")
        if not payload.get("email_verified"):
            raise serializers.ValidationError("Email de Google no verificado.")

        self._google_payload = payload
        return value

    def create(self, validated_data):
        payload = self._google_payload
        email = payload["email"]
        full_name = payload.get("name", email.split("@")[0])

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            tenant = Tenant.objects.create(name=full_name)
            user = User.objects.create_user(
                email=email,
                password=None,
                full_name=full_name,
                tenant=tenant,
                role=User.Role.ADMIN,
                is_active=True,
            )

        return generate_tokens_for_user(user)

