import logging
import re

import requests as http_requests
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from core.models import Company, Tenant

from .models import EmailConfirmationToken, PasswordResetToken, User
from .services import generate_tokens_for_user, send_confirmation_email

logger = logging.getLogger(__name__)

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
            data = super().validate(attrs)
            data['must_change_password'] = self.user.must_change_password
            return data
        except (AuthenticationFailed, serializers.ValidationError):
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR)


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = ['id', 'nit', 'nombre_legal', 'direccion', 'codigo_licencia', 'created_at']
        read_only_fields = ['id', 'created_at']


class RegisterSerializer(serializers.Serializer):
    # User fields
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    full_name = serializers.CharField(max_length=255)
    license_code = serializers.CharField(required=False, allow_blank=True, write_only=True)
    phone     = serializers.CharField(required=False, allow_blank=True, default='')
    cargo     = serializers.CharField(required=False, allow_blank=True, default='')
    documento = serializers.CharField(required=False, allow_blank=True, default='')
    direccion = serializers.CharField(required=False, allow_blank=True, default='')
    # Company fields
    farm_name    = serializers.CharField(max_length=255)
    nit          = serializers.CharField(required=False, allow_blank=True, default='', max_length=30)
    nombre_legal = serializers.CharField(required=False, allow_blank=True, default='', max_length=255)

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

    def validate_documento(self, value):
        if not value:
            return value
        existing = User.objects.filter(documento=value).select_related('tenant').first()
        if existing:
            raise serializers.ValidationError({
                "code": "document_already_exists",
                "empresa": existing.tenant.name if existing.tenant else "",
                "documento": value,
                "mensaje": "Ya existe una cuenta con este documento. Contáctanos si necesitas ayuda.",
            })
        return value

    def validate_nit(self, value):
        if not value:
            return value
        if Tenant.objects.filter(nit=value).exists():
            raise serializers.ValidationError({
                "code": "nit_already_exists",
                "nit": value,
                "mensaje": "Ya existe una empresa registrada con este NIT.",
            })
        return value

    def create(self, validated_data):
        from billing.models import LicenseCode
        from datetime import timedelta

        from django.db import transaction
        from django.utils import timezone

        code_str     = validated_data.pop('license_code', '').strip().upper()
        farm_name    = validated_data.pop('farm_name')
        nit          = validated_data.pop('nit', '')
        nombre_legal = validated_data.pop('nombre_legal', '') or farm_name

        with transaction.atomic():
            tenant = Tenant.objects.create(name=farm_name)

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
                    raise serializers.ValidationError(
                        {'license_code': 'Código de licencia inválido o ya utilizado.'}
                    )
            else:
                tenant.plan = 'semilla'
                tenant.trial_ends_at = timezone.now() + timedelta(days=30)
                tenant.save()

            now = timezone.now()
            user = User.objects.create_user(
                email=validated_data["email"],
                password=validated_data["password"],
                full_name=validated_data["full_name"],
                tenant=tenant,
                role=User.Role.ADMIN,
                is_active=False,
                phone=validated_data.get('phone', ''),
                cargo=validated_data.get('cargo', ''),
                documento=validated_data.get('documento', ''),
                direccion=validated_data.get('direccion', ''),
                trial_start_date=now,
                trial_end_date=now + timedelta(days=30),
                plan=User.Plan.TRIAL,
                trial_status=User.TrialStatus.ACTIVE,
                subscription_status=User.SubscriptionStatus.ACTIVE,
            )

            Company.objects.create(
                tenant=tenant,
                owner=user,
                nit=nit,
                nombre_legal=nombre_legal,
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



class InviteSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=255)
    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=['admin', 'operator', 'readonly'])
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    cargo = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    documento = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    direccion = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("Email ya existe en TerraCore")
        return value


class GoogleOAuthSerializer(serializers.Serializer):
    access_token = serializers.CharField()

    def validate_access_token(self, value):
        try:
            response = http_requests.get(
                'https://www.googleapis.com/oauth2/v3/userinfo',
                headers={'Authorization': f'Bearer {value}'},
                timeout=5,
            )
        except http_requests.exceptions.Timeout:
            raise serializers.ValidationError(
                'Tiempo de espera agotado al contactar Google. Intenta de nuevo.'
            )
        except http_requests.exceptions.ConnectionError:
            raise serializers.ValidationError(
                'Error de conexión al contactar Google. Verifica tu red.'
            )
        except http_requests.exceptions.RequestException:
            logger.exception("Google OAuth userinfo request failed")
            raise serializers.ValidationError(
                'Error al contactar Google. Intenta de nuevo.'
            )
        if response.status_code != 200:
            raise serializers.ValidationError('Token de Google inválido.')
        return response.json()

    def create(self, validated_data):
        payload = validated_data['access_token']
        email = payload["email"]
        full_name = payload.get("name", email.split("@")[0])

        is_new = False
        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            from django.utils import timezone
            from datetime import timedelta
            tenant = Tenant.objects.create(name=full_name)
            tenant.plan = 'semilla'
            tenant.trial_ends_at = timezone.now() + timedelta(days=30)
            tenant.save()
            now = timezone.now()
            user = User.objects.create_user(
                email=email,
                password=None,
                full_name=full_name,
                tenant=tenant,
                role=User.Role.ADMIN,
                is_active=True,
                trial_start_date=now,
                trial_end_date=now + timedelta(days=30),
                plan=User.Plan.TRIAL,
                trial_status=User.TrialStatus.ACTIVE,
                subscription_status=User.SubscriptionStatus.ACTIVE,
            )
            Company.objects.create(
                tenant=tenant,
                owner=user,
                nombre_legal=full_name,
            )
            is_new = True

        tokens = generate_tokens_for_user(user)
        tokens['is_new_user'] = is_new
        return tokens

