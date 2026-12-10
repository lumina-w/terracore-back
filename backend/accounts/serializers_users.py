from rest_framework import serializers

from accounts.avatar import avatar_url
from accounts.models import User
from accounts.services import terms_acceptance_required
from core.validators import (
    validate_address_text,
    validate_company_text,
    validate_documento_for_type,
    validate_job_title,
    validate_nit,
    validate_not_future,
    validate_person_name,
    validate_phone_with_dial_code,
)


class ProfileFieldsMixin:
    """Validación de nombre, cargo, teléfono y documento de un usuario.

    Un valor que el usuario ya tiene guardado y llega igual no se vuelve a
    validar: los usuarios anteriores a estas reglas (teléfono sin indicativo,
    documento sin tipo) deben poder editar otros campos sin que el formulario,
    que reenvía todo, los rechace.
    """

    def _is_unchanged(self, field, value):
        return self.instance is not None and getattr(self.instance, field, None) == value

    def validate_full_name(self, value):
        return value if self._is_unchanged("full_name", value) else validate_person_name(value)

    def validate_position(self, value):
        return value if self._is_unchanged("position", value) else validate_job_title(value)

    def validate_phone(self, value):
        value = (value or "").strip()
        if self._is_unchanged("phone", value):
            return value
        return validate_phone_with_dial_code(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if "documento" in attrs or "documento_tipo" in attrs:
            tipo = attrs.get("documento_tipo", getattr(self.instance, "documento_tipo", ""))
            documento = attrs.get("documento", getattr(self.instance, "documento", ""))
            same = self.instance is not None and (
                documento == self.instance.documento and tipo == self.instance.documento_tipo
            )
            if tipo and not same:
                attrs["documento"] = validate_documento_for_type(tipo, documento)
        return attrs


class AvatarUrlMixin(serializers.Serializer):
    """`avatar` as the relative url of the photo (`/media/avatars/<uuid>.webp`) or null.

    Read-only everywhere: the photo only changes through `users/me/avatar/`, which
    validates and re-encodes it.
    """

    avatar = serializers.SerializerMethodField()

    def get_avatar(self, obj):
        return avatar_url(obj)


class UserListSerializer(AvatarUrlMixin, serializers.ModelSerializer):
    company_direction = serializers.SerializerMethodField()

    def get_company_direction(self, obj):
        if not obj.tenant:
            return ""
        company = obj.tenant.companies.order_by("created_at").first()
        return company.direction if company else ""

    class Meta:
        model = User
        fields = [
            "id",
            "code",
            "full_name",
            "email",
            "role",
            "phone",
            "position",
            "documento_tipo",
            "documento",
            "notes",
            "company_direction",
            "avatar",
            "is_active",
            "created_at",
            "date_joined",
            "last_login",
        ]
        read_only_fields = ["id", "code", "created_at", "last_login"]

    def validate_date_joined(self, value):
        return validate_not_future(value, "La fecha de ingreso")


class UserDirectorySerializer(AvatarUrlMixin, serializers.ModelSerializer):
    """Vista reducida de `GET auth/users/` para quien no es admin.

    Los selectores de responsable (Producción) y de veterinario (Salud Animal)
    necesitan saber quién es quién en la finca, no el correo, el teléfono ni el
    documento de sus compañeros. Esos datos siguen siendo solo para el admin.
    """

    class Meta:
        model = User
        fields = ["id", "code", "full_name", "role", "position", "avatar", "is_active"]
        read_only_fields = fields


def _validate_role_for_plan(serializer, value):
    request = serializer.context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant and tenant.plan == "semilla":
        allowed = {User.Role.ADMIN, User.Role.OPERATOR}
        if value not in allowed:
            raise serializers.ValidationError("Solo roles Admin y Operario permitidos en Semilla.")
    return value


class UserCreateSerializer(ProfileFieldsMixin, serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "full_name",
            "email",
            "role",
            "phone",
            "position",
            "documento_tipo",
            "documento",
            "is_active",
            "notes",
            "date_joined",
        ]
        extra_kwargs = {
            "full_name": {"required": True, "allow_blank": False},
            "role": {"required": True},
            "phone": {"required": True, "allow_blank": False},
            "position": {"required": True, "allow_blank": False},
            "documento_tipo": {"required": True, "allow_blank": False},
            "documento": {"required": True, "allow_blank": False},
            "is_active": {"required": False},
            "notes": {"required": False, "allow_blank": True},
            "date_joined": {"required": False},
        }

    def validate_email(self, value):
        value = User.objects.normalize_email(value)
        if User.objects.by_email(value).exists():
            raise serializers.ValidationError("Ya existe un usuario con este correo.")
        return value

    def validate_date_joined(self, value):
        return validate_not_future(value, "La fecha de ingreso")

    def validate_role(self, value):
        return _validate_role_for_plan(self, value)

    def validate(self, attrs):
        # `role` es opcional y el modelo lo pone en `readonly` si no llega, así
        # que un POST sin rol en Semilla creaba un Colaborador sin pasar por
        # validate_role. Se valida el rol que de verdad se va a guardar.
        if "role" not in attrs:
            try:
                _validate_role_for_plan(self, User._meta.get_field("role").default)
            except serializers.ValidationError as exc:
                raise serializers.ValidationError({"role": exc.detail}) from None
        return super().validate(attrs)


class UserUpdateSerializer(ProfileFieldsMixin, serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "full_name",
            "email",
            "role",
            "phone",
            "position",
            "documento_tipo",
            "documento",
            "is_active",
            "notes",
        ]

    def validate_role(self, value):
        # Reenviar el rol que el usuario ya tiene no es un cambio de rol: un
        # Colaborador creado antes de pasar a Semilla se tiene que poder editar.
        if self.instance is not None and value == self.instance.role:
            return value
        return _validate_role_for_plan(self, value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        required = ("full_name", "role", "phone", "position", "documento_tipo", "documento")
        # Only fields sent in this request: legacy users with empty profile data must stay
        # editable (e.g. toggling is_active) without being forced to complete it first.
        errors = {
            field: "Este campo es obligatorio."
            for field in required
            if field in attrs and not str(attrs[field] or "").strip()
        }
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class MeSerializer(ProfileFieldsMixin, AvatarUrlMixin, serializers.ModelSerializer):
    tenant_name = serializers.SerializerMethodField()
    farm_name = serializers.SerializerMethodField()
    nit = serializers.SerializerMethodField()
    company_direction = serializers.SerializerMethodField()
    is_trial_expired = serializers.BooleanField(read_only=True)
    days_remaining = serializers.SerializerMethodField()
    has_usable_password = serializers.SerializerMethodField()
    terms_acceptance_required = serializers.SerializerMethodField()

    def get_terms_acceptance_required(self, obj):
        # Solo lectura: le falta aceptar los Términos (`POST users/me/accept-terms/`).
        return terms_acceptance_required(obj)

    def validate_email(self, value):
        # El correo se puede cambiar desde el perfil. Se normaliza igual que en el alta y
        # no puede ser el de otra cuenta (insensible a mayúsculas); el propio no cuenta.
        value = User.objects.normalize_email(value)
        taken = User.objects.by_email(value).exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError("Ya existe un usuario con este correo.")
        return value

    def get_has_usable_password(self, obj):
        # Solo lectura: una cuenta creada con Google no tiene contraseña propia
        # hasta que la define en change-password/.
        return obj.has_usable_password()

    def get_tenant_name(self, obj):
        return obj.tenant.name if obj.tenant else ""

    def get_farm_name(self, obj):
        # Una cuenta creada con Google nace con un nombre provisional de la
        # empresa que el usuario nunca escribió (`name_is_provisional`): el
        # perfil lo muestra vacío hasta que lo diligencie. `tenant_name` sigue devolviendo el real.
        if not obj.tenant or obj.tenant.name_is_provisional:
            return ""
        return obj.tenant.name

    def get_nit(self, obj):
        if not obj.tenant:
            return ""
        company = obj.tenant.companies.order_by("created_at").first()
        return company.nit if company else ""

    def get_company_direction(self, obj):
        if not obj.tenant:
            return ""
        company = obj.tenant.companies.order_by("created_at").first()
        return company.direction if company else ""

    def get_days_remaining(self, obj):
        if obj.trial_end_date is None or obj.is_trial_expired:
            return 0
        from django.utils import timezone

        delta = obj.trial_end_date - timezone.now()
        return max(0, delta.days)

    class Meta:
        model = User
        fields = [
            "id",
            "code",
            "full_name",
            "email",
            "role",
            "phone",
            "position",
            "documento_tipo",
            "documento",
            "notes",
            "company_direction",
            "avatar",
            "is_active",
            "created_at",
            "date_joined",
            "last_login",
            "tenant_name",
            "farm_name",
            "nit",
            "trial_status",
            "subscription_status",
            "trial_start_date",
            "trial_end_date",
            "is_trial_expired",
            "days_remaining",
            "must_change_password",
            "has_usable_password",
            "terms_acceptance_required",
        ]
        read_only_fields = [
            "id",
            "code",
            "created_at",
            "role",
            "is_active",
            "date_joined",
            "last_login",
            "trial_status",
            "subscription_status",
            "trial_start_date",
            "trial_end_date",
            "must_change_password",
        ]


class CompanyProfileSerializer(serializers.Serializer):
    """Datos de la empresa que un admin edita con `PATCH auth/users/me/`.

    Todos opcionales; un campo ausente o `null` deja el valor actual.
    """

    farm_name = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=255,
        validators=[validate_company_text],
    )
    nit = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30)

    def validate_nit(self, value):
        # Reenviar el NIT que la empresa ya tiene no lo vuelve a validar: los guardados
        # antes de verificar el dígito de verificación siguen siendo editables.
        if value is None:
            return value
        current = self.context.get("current_nit")
        if current is not None and value.strip() == current:
            return value
        return validate_nit(value)

    company_direction = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=255,
        validators=[validate_address_text],
    )
    nombre_legal = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=255,
        validators=[validate_company_text],
    )
