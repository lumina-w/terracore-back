import logging
import secrets
import unicodedata

import requests as http_requests
from django.conf import settings
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer

from accounts.constants import GOOGLE_PROVISIONAL_TENANT_NAME
from accounts.models import EmailConfirmationToken, PasswordResetToken, User
from accounts.services import (
    SESSION_VERSION_CLAIM,
    TERMS_REQUIRED_MSG,
    TermsAcceptanceRequired,
    ensure_refresh_session_is_current,
    generate_tokens_for_user,
    password_policy_errors,
    send_confirmation_email,
    terms_acceptance_fields,
    terms_acceptance_required,
)
from core.models import Company, Tenant
from core.validators import (
    validate_address_text,
    validate_company_text,
    validate_documento_for_type,
    validate_job_title,
    validate_nit,
    validate_person_name,
    validate_phone_with_dial_code,
)

logger = logging.getLogger(__name__)

_GENERIC_AUTH_ERROR = "Credenciales inválidas."


class LoginLocationSerializer(serializers.Serializer):
    latitude = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=-90, max_value=90)
    longitude = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=-180, max_value=180
    )
    accuracy_meters = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, max_value=50_000
    )


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        if user.tenant_id is None:
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR)
        token = super().get_token(user)
        token["tenant_id"] = str(user.tenant_id)
        token["role"] = user.role
        token[SESSION_VERSION_CLAIM] = user.session_version
        return token

    def validate(self, attrs):
        try:
            data = super().validate(attrs)
            data["must_change_password"] = self.user.must_change_password
            data["terms_acceptance_required"] = terms_acceptance_required(self.user)
            return data
        except AuthenticationFailed, serializers.ValidationError:
            raise serializers.ValidationError(_GENERIC_AUTH_ERROR) from None


class SessionTokenRefreshSerializer(TokenRefreshSerializer):
    """El refresh de simplejwt, que además no renueva una sesión cerrada por un
    cambio de contraseña (`accounts.services.session_is_current`)."""

    def validate(self, attrs):
        ensure_refresh_session_is_current(attrs["refresh"])
        return super().validate(attrs)


class AcceptTermsField(serializers.BooleanField):
    """`accept_terms`: la aceptación de los Términos y la Política de privacidad.

    Solo vale `true`. Ausente, `false`, `null` o cualquier otra cosa es el mismo
    error de campo, en español.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("write_only", True)
        kwargs.setdefault(
            "error_messages", dict.fromkeys(("required", "invalid", "null"), TERMS_REQUIRED_MSG)
        )
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if super().to_internal_value(data) is not True:
            self.fail("required")
        return True


class AcceptTermsSerializer(serializers.Serializer):
    accept_terms = AcceptTermsField()


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = ["id", "nit", "nombre_legal", "direction", "codigo_licencia", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_nombre_legal(self, value):
        return validate_company_text(value)

    def validate_direction(self, value):
        return validate_address_text(value)

    def validate_nit(self, value):
        if self.instance is not None and self.instance.nit == value:
            return value
        return validate_nit(value)


class RegisterSerializer(serializers.Serializer):
    # User fields
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    full_name = serializers.CharField(max_length=255, validators=[validate_person_name])
    license_code = serializers.CharField(required=False, allow_blank=True, write_only=True)
    referral_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, write_only=True, default=None
    )
    # La casilla "Acepto los Términos y la Política de privacidad" del formulario.
    accept_terms = AcceptTermsField()
    phone = serializers.CharField(
        required=False, allow_blank=True, default="", validators=[validate_phone_with_dial_code]
    )
    position = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=100,
        validators=[validate_job_title],
    )
    documento_tipo = serializers.ChoiceField(
        choices=User.DocumentType.choices, required=False, allow_blank=True, default=""
    )
    documento = serializers.CharField(required=False, allow_blank=True, default="", max_length=50)
    # Company fields
    farm_name = serializers.CharField(max_length=255, validators=[validate_company_text])
    nit = serializers.CharField(required=False, allow_blank=True, default="", max_length=30)
    nombre_legal = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=255,
        validators=[validate_company_text],
    )
    company_direction = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=255,
        validators=[validate_address_text],
    )

    def validate_password(self, value):
        errors = password_policy_errors(value)
        if errors:
            raise serializers.ValidationError(errors)
        return value

    def validate_email(self, value):
        return User.objects.normalize_email(value)

    def validate_referral_code(self, value):
        from billing.services import REFERRAL_INVALID_MSG
        from core.models import ReferralCode

        code = (value or "").strip().upper()
        if code and not ReferralCode.objects.filter(code=code, is_active=True).exists():
            raise serializers.ValidationError(REFERRAL_INVALID_MSG)
        return value

    def validate_license_code(self, value):
        from billing.models import LicenseCode
        from billing.services import PlanNotSellable, plan_is_sellable

        code = value.strip().upper()
        if code:
            license_code = LicenseCode.objects.filter(code=code, is_used=False).first()
            if license_code is None:
                raise serializers.ValidationError("Código de licencia inválido o ya utilizado.")
            if not plan_is_sellable(license_code.plan):
                raise serializers.ValidationError(PlanNotSellable.detail)
        return value

    def validate(self, attrs):
        documento = (attrs.get("documento") or "").strip()
        tipo = attrs.get("documento_tipo") or ""
        if documento and not tipo:
            raise serializers.ValidationError({"documento_tipo": "Elige el tipo de documento."})
        if documento:
            attrs["documento"] = validate_documento_for_type(tipo, documento)
            if User.objects.filter(documento=attrs["documento"]).exists():
                raise serializers.ValidationError(
                    {
                        "documento": "Ya existe una cuenta con este documento. "
                        "Contáctanos si necesitas ayuda."
                    }
                )
        return attrs

    def validate_nit(self, value):
        value = validate_nit(value)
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
            PlanNotSellable,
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
                try:
                    redeemed = redeem_license(tenant, code_str)
                except PlanNotSellable as exc:
                    raise serializers.ValidationError({"license_code": exc.detail}) from None
                if redeemed is None:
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
                documento_tipo=validated_data.get("documento_tipo", ""),
                documento=validated_data.get("documento", ""),
                trial_start_date=now,
                trial_end_date=now + timedelta(days=TRIAL_DAYS),
                trial_status=User.TrialStatus.ACTIVE,
                subscription_status=User.SubscriptionStatus.ACTIVE,
                # `accept_terms` ya se validó: la cuenta nace con su constancia.
                **terms_acceptance_fields(now),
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
            .filter(user__email__iexact=attrs["email"].strip())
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


GOOGLE_PEOPLE_URL = "https://people.googleapis.com/v1/people/me"

# Indicativos de país de dos dígitos (los de uno son 1 y 7; el resto, tres).
_TWO_DIGIT_DIAL_CODES = frozenset(
    "20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 "
    "60 61 62 63 64 65 66 81 82 84 86 90 91 92 93 94 95 98".split()
)


def split_e164(digits):
    """`573001234567` -> `("57", "3001234567")`, o None si no encaja."""
    if not digits or digits[0] == "0":
        return None
    if digits[0] in "17":
        cc = digits[0]
    elif digits[:2] in _TWO_DIGIT_DIAL_CODES:
        cc = digits[:2]
    else:
        cc = digits[:3]
    national = digits[len(cc) :]
    if not 6 <= len(national) <= 14:
        return None
    return cc, national


def normalize_google_phone(entry, locale):
    """Teléfono de la People API como `+<país> <número>`, o None si no se puede."""
    canonical = (entry.get("canonicalForm") or "").strip()
    raw = (entry.get("value") or "").strip()
    for candidate in (canonical, raw):
        if candidate.startswith("+"):
            parts = split_e164("".join(ch for ch in candidate if ch.isdigit()))
            return f"+{parts[0]} {parts[1]}" if parts else None
    digits = "".join(ch for ch in raw if ch.isdigit())
    region = locale.split("-")[-1].upper() if "-" in (locale or "") else ""
    if len(region) != 2 or not region.isalpha():
        region = "CO"
    if region == "CO" and len(digits) == 10:
        return f"+57 {digits}"
    return None


def _clean_google_name(value):
    """Nombre de Google reducido a lo que admite `full_name`; None si no queda nada."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(
        ch
        for ch in value
        if ch.isalpha() or unicodedata.category(ch).startswith("M") or ch in " '’-."
    )
    cleaned = " ".join(cleaned.split())[:255]
    return cleaned or None


def _google_str(value, limit=255):
    return value[:limit] if isinstance(value, str) and value else None


def _google_truthy(value):
    """tokeninfo devuelve los booleanos como strings ("true"/"false")."""
    return value is True or (isinstance(value, str) and value.lower() == "true")


class GoogleOAuthSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    # Solo se aplica si la cuenta es nueva; en una existente se ignora.
    referral_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, write_only=True, default=None
    )
    # Opcional: entrar a una cuenta que ya existe no lo necesita. Crear una sí
    # (`create`), y sin él no se crea nada.
    accept_terms = serializers.BooleanField(
        required=False,
        default=False,
        write_only=True,
        error_messages=dict.fromkeys(("invalid", "null"), TERMS_REQUIRED_MSG),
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
            logger.error("Google OAuth request failed")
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
            logger.error("Google tokeninfo endpoint returned invalid JSON")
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

        userinfo = {}
        response = self._google_get(
            GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {value}"}
        )
        if response.status_code == 200:
            try:
                data = response.json()
                userinfo = data if isinstance(data, dict) else {}
            except ValueError:
                logger.error("Google userinfo endpoint returned invalid JSON")

        profile = {
            "name": _google_str(userinfo.get("name")),
            "given_name": _google_str(userinfo.get("given_name")),
            "family_name": _google_str(userinfo.get("family_name")),
            "phone": self._google_phone(value, userinfo.get("locale")),
            "picture": _google_str(userinfo.get("picture"), 1000),
            "locale": _google_str(userinfo.get("locale"), 20),
            "email": email,
        }
        full_name = _clean_google_name(profile["name"]) or email.split("@")[0]
        return {"email": email, "name": full_name, "profile": profile}

    def _google_phone(self, access_token, locale):
        """Teléfono de la People API; best-effort: nunca hace fallar el login.

        Exige el scope `user.phonenumbers.read` en el token. Sin él, o con
        cualquier fallo de red o de formato, devuelve None. No se registra el
        token ni el contenido de la respuesta (son datos personales).
        """
        try:
            response = http_requests.get(
                GOOGLE_PEOPLE_URL,
                params={"personFields": "phoneNumbers,names"},
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=3,
            )
            if response.status_code != 200:
                logger.warning(
                    "Google People API no entregó teléfono (status=%s)", response.status_code
                )
                return None
            numbers = response.json().get("phoneNumbers") or []
            entries = [n for n in numbers if isinstance(n, dict)]
            entries.sort(key=lambda n: not (n.get("metadata") or {}).get("primary", False))
            for entry in entries:
                phone = normalize_google_phone(entry, locale or "")
                if phone:
                    return phone
        except Exception:
            logger.error("Google People API: could not read the phone number")
        return None

    def create(self, validated_data):
        payload = validated_data["access_token"]
        email = payload["email"]
        full_name = payload["name"]

        is_new = False
        try:
            user = User.objects.get_by_natural_key(email)
        except User.DoesNotExist:
            # El correo no tiene cuenta: crearla exige la aceptación. Sin ella no
            # queda nada creado y la vista responde `terms_required`.
            if validated_data.get("accept_terms") is not True:
                raise TermsAcceptanceRequired from None

            from datetime import timedelta

            from django.db import transaction
            from django.utils import timezone

            from billing.services import TRIAL_DAYS, apply_referral_code, start_trial

            with transaction.atomic():
                now = timezone.now()
                tenant = Tenant.objects.create(
                    name=GOOGLE_PROVISIONAL_TENANT_NAME, name_is_provisional=True
                )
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
                    phone=payload["profile"]["phone"] or "",
                    trial_start_date=now,
                    trial_end_date=now + timedelta(days=TRIAL_DAYS),
                    trial_status=User.TrialStatus.ACTIVE,
                    subscription_status=User.SubscriptionStatus.ACTIVE,
                    **terms_acceptance_fields(now),
                )
                Company.objects.create(
                    tenant=tenant,
                    owner=user,
                    nombre_legal=GOOGLE_PROVISIONAL_TENANT_NAME,
                )
            is_new = True

        tokens = generate_tokens_for_user(user)
        tokens["is_new_user"] = is_new
        tokens["profile"] = payload["profile"]
        tokens["terms_acceptance_required"] = terms_acceptance_required(user)
        return tokens
