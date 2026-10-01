import logging
import secrets

import requests as http_requests
from django.conf import settings
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from core.models import Company, Tenant

from .models import EmailConfirmationToken, PasswordResetToken, User
from .services import generate_tokens_for_user, password_policy_errors, send_confirmation_email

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
            data["must_change_password"] = self.user.must_change_password
            return data
        except AuthenticationFailed, serializers.ValidationError:
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR) from None


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = ["id", "nit", "nombre_legal", "direction", "codigo_licencia", "created_at"]
        read_only_fields = ["id", "created_at"]


class RegisterSerializer(serializers.Serializer):
    # User fields
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    full_name = serializers.CharField(max_length=255)
    license_code = serializers.CharField(required=False, allow_blank=True, write_only=True)
    referral_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, write_only=True, default=None
    )
    phone = serializers.CharField(required=False, allow_blank=True, default="")
    position = serializers.CharField(required=False, allow_blank=True, default="")
    documento = serializers.CharField(required=False, allow_blank=True, default="")
    # Company fields
    farm_name = serializers.CharField(max_length=255)
    nit = serializers.CharField(required=False, allow_blank=True, default="", max_length=30)
    nombre_legal = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=255
    )
    company_direction = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_password(self, value):
        errors = password_policy_errors(value)
        if errors:
            raise serializers.ValidationError(errors)
        return value

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("Ya existe un usuario con ese email.")
        return value

    def validate_documento(self, value):
        # Este endpoint es público. Devolver el nombre del tenant dueño del
        # documento entregaba datos de otro cliente a cualquiera que probara
        # números de cédula, así que solo se responde que está en uso.
        if not value:
            return value
        if User.objects.filter(documento=value).exists():
            raise serializers.ValidationError(
                "Ya existe una cuenta con este documento. Contáctanos si necesitas ayuda."
            )
        return value

    def validate_nit(self, value):
        if not value:
            return value
        if Tenant.objects.filter(nit=value).exists():
            raise serializers.ValidationError("Ya existe una empresa registrada con este NIT.")
        return value

    def create(self, validated_data):
        from datetime import timedelta

        from django.db import transaction
        from django.utils import timezone

        from billing.services import (
            TRIAL_DAYS,
            apply_referral_code,
            redeem_license,
            start_trial,
        )

        code_str = validated_data.pop("license_code", "").strip().upper()
        ref_code = validated_data.pop("referral_code", None)
        farm_name = validated_data.pop("farm_name")
        nit = validated_data.pop("nit", "")
        nombre_legal = validated_data.pop("nombre_legal", "") or farm_name

        with transaction.atomic():
            now = timezone.now()
            tenant = Tenant.objects.create(name=farm_name)

            # Valida contra el catálogo dentro de la transacción: un código
            # inválido deshace el alta y no deja tenant huérfano.
            apply_referral_code(tenant, ref_code)

            if code_str:
                # Mismo canje que `billing/activate/`: con la fila del código
                # bloqueada (`select_for_update`). Sin el bloqueo, dos registros
                # simultáneos con el mismo código lo leían libre los dos y
                # creaban dos cuentas con una sola licencia. El rechazo sale
                # dentro de la transacción del alta, así que no queda tenant.
                if redeem_license(tenant, code_str) is None:
                    raise serializers.ValidationError(
                        {"license_code": "Código de licencia inválido o ya utilizado."}
                    )
            else:
                tenant.plan = "semilla"
                tenant.save()
                # La prueba corre desde el registro, sin tarjeta: es lo que
                # vence y pasa la cuenta a solo lectura. Antes solo la abría la
                # primera tarjeta y sin ella no vencía nunca.
                start_trial(tenant, now)

            user = User.objects.create_user(
                email=validated_data["email"],
                password=validated_data["password"],
                full_name=validated_data["full_name"],
                tenant=tenant,
                role=User.Role.ADMIN,
                is_active=False,
                phone=validated_data.get("phone", ""),
                position=validated_data.get("position", ""),
                documento=validated_data.get("documento", ""),
                trial_start_date=now,
                trial_end_date=now + timedelta(days=TRIAL_DAYS),
                trial_status=User.TrialStatus.ACTIVE,
                subscription_status=User.SubscriptionStatus.ACTIVE,
            )

            Company.objects.create(
                tenant=tenant,
                owner=user,
                nit=nit,
                nombre_legal=nombre_legal,
                direction=validated_data.get("company_direction", ""),
            )

            token = EmailConfirmationToken.create_for_user(user)
            send_confirmation_email(user.email, token.code)

        return {"detail": "Cuenta creada. Revisa tu email para confirmar."}


class ConfirmEmailSerializer(serializers.Serializer):
    """
    Exige email + código. Sin el email, acertar cualquier código de los 10^6
    posibles activaba una cuenta ajena y devolvía sus JWT; atarlo obliga a
    apuntar a una cuenta concreta y hace que MAX_ATTEMPTS sea efectivo.
    """

    email = serializers.EmailField()
    code = serializers.CharField(max_length=6, min_length=6)

    # Un único mensaje para todos los fallos: no revela si el email existe, si
    # ya está confirmado, si el código expiró o si simplemente no coincide.
    _GENERIC_ERROR = "Código inválido o expirado."

    def validate(self, attrs):
        token = (
            EmailConfirmationToken.objects.select_related("user")
            .filter(user__email=attrs["email"].strip().lower())
            .first()
        )
        if token is None or not token.is_valid():
            raise serializers.ValidationError({"code": self._GENERIC_ERROR})

        if not secrets.compare_digest(token.code, attrs["code"]):
            token.register_failed_attempt()
            raise serializers.ValidationError({"code": self._GENERIC_ERROR})

        self._token = token
        return attrs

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
            raise serializers.ValidationError(
                {"token": "El enlace es inválido o expiró."}
            ) from None

        if not reset_token.is_valid():
            raise serializers.ValidationError({"token": "El enlace es inválido o expiró."})

        # Misma regla que el registro y el cambio de contraseña: este endpoint
        # es también por donde un usuario invitado crea su primera contraseña.
        policy_errors = password_policy_errors(attrs["new_password"])
        if policy_errors:
            raise serializers.ValidationError({"new_password": policy_errors})
        try:
            validate_password(attrs["new_password"], user=reset_token.user)
        except DjangoValidationError as e:
            raise serializers.ValidationError({"new_password": list(e.messages)}) from e

        attrs["_reset_token"] = reset_token
        return attrs


GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"


def _google_truthy(value):
    """tokeninfo devuelve los booleanos como strings ("true"/"false")."""
    return value is True or (isinstance(value, str) and value.lower() == "true")


class GoogleOAuthSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    # Solo se aplica si la cuenta es nueva; en una existente se ignora.
    referral_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, write_only=True, default=None
    )

    def _google_get(self, url, **kwargs):
        try:
            return http_requests.get(url, timeout=5, **kwargs)
        except http_requests.exceptions.Timeout:
            raise serializers.ValidationError(
                "Tiempo de espera agotado al contactar Google. Intenta de nuevo."
            ) from None
        except http_requests.exceptions.ConnectionError:
            raise serializers.ValidationError(
                "Error de conexión al contactar Google. Verifica tu red."
            ) from None
        except http_requests.exceptions.RequestException:
            logger.exception("Google OAuth request to %s failed", url)
            raise serializers.ValidationError(
                "Error al contactar Google. Intenta de nuevo."
            ) from None

    def validate_access_token(self, value):
        # tokeninfo es el único endpoint que dice PARA QUÉ app se emitió el
        # token. Sin este paso, un access_token emitido a cualquier otra
        # aplicación de Google sirve para entrar aquí: quien recolecte tokens
        # de sus propios usuarios puede suplantarlos en TerraCore.
        allowed = settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS
        if not allowed:
            logger.error("GOOGLE_OAUTH_ALLOWED_CLIENT_IDS vacío: se rechaza el login con Google")
            raise serializers.ValidationError(
                "El login con Google no está configurado. Usa email y contraseña."
            )

        info = self._google_get(GOOGLE_TOKENINFO_URL, params={"access_token": value})
        if info.status_code != 200:
            raise serializers.ValidationError("Token de Google inválido.")

        try:
            token_info = info.json()
        except ValueError:
            logger.exception("Google tokeninfo endpoint returned invalid JSON")
            raise serializers.ValidationError(
                "Error al validar el token. Intenta de nuevo."
            ) from None

        if token_info.get("aud") not in allowed:
            logger.warning(
                "Google OAuth: token emitido para una app ajena (aud=%s)",
                token_info.get("aud"),
            )
            raise serializers.ValidationError("Token de Google inválido.")

        email = (token_info.get("email") or "").strip().lower()
        if not email:
            raise serializers.ValidationError(
                "Tu cuenta de Google no expone un email. Usa email y contraseña."
            )

        # Sin esta comprobación, una cuenta de Google con un email no
        # verificado puede reclamar el email de un usuario ya existente y
        # quedarse con su cuenta sin saber la contraseña.
        if not _google_truthy(token_info.get("email_verified")):
            raise serializers.ValidationError(
                "Tu email de Google no está verificado. Verifícalo e intenta de nuevo."
            )

        profile = self._google_get(
            GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {value}"}
        )
        name = None
        if profile.status_code == 200:
            try:
                name = profile.json().get("name")
            except ValueError:
                logger.exception("Google userinfo endpoint returned invalid JSON")

        return {"email": email, "name": name or email.split("@")[0]}

    def create(self, validated_data):
        payload = validated_data["access_token"]
        email = payload["email"]
        full_name = payload.get("name", email.split("@")[0])

        is_new = False
        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            from datetime import timedelta

            from django.db import transaction
            from django.utils import timezone

            from billing.services import TRIAL_DAYS, apply_referral_code, start_trial

            with transaction.atomic():
                now = timezone.now()
                tenant = Tenant.objects.create(name=full_name)
                tenant.plan = "semilla"
                tenant.save()
                # Un código inválido deshace el alta completa (sin tenant huérfano).
                apply_referral_code(tenant, validated_data.get("referral_code"))
                # Mismo alta que el registro sin licencia: la prueba corre desde ya.
                start_trial(tenant, now)
                user = User.objects.create_user(
                    email=email,
                    password=None,
                    full_name=full_name,
                    tenant=tenant,
                    role=User.Role.ADMIN,
                    is_active=True,
                    trial_start_date=now,
                    trial_end_date=now + timedelta(days=TRIAL_DAYS),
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
        tokens["is_new_user"] = is_new
        return tokens
