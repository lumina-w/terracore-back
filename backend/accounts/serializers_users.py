from rest_framework import serializers

from core.validators import validate_not_future

from .models import User


class UserListSerializer(serializers.ModelSerializer):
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
            "documento",
            "company_direction",
            "is_active",
            "date_joined",
            "last_login",
        ]
        read_only_fields = ["id", "code", "last_login"]

    def validate_date_joined(self, value):
        return validate_not_future(value, "La fecha de ingreso")


class UserDirectorySerializer(serializers.ModelSerializer):
    """Vista reducida de `GET auth/users/` para quien no es admin.

    Los selectores de responsable (Producción) y de veterinario (Salud Animal)
    necesitan saber quién es quién en la finca, no el correo, el teléfono ni el
    documento de sus compañeros. Esos datos siguen siendo solo para el admin.
    """

    class Meta:
        model = User
        fields = ["id", "code", "full_name", "role", "position", "is_active"]
        read_only_fields = fields


def _validate_role_for_plan(serializer, value):
    request = serializer.context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant and tenant.plan == "semilla":
        allowed = {User.Role.ADMIN, User.Role.OPERATOR}
        if value not in allowed:
            raise serializers.ValidationError("Solo roles Admin y Operario permitidos en Semilla.")
    return value


class UserCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["full_name", "email", "role", "phone", "position", "documento", "date_joined"]
        extra_kwargs = {"date_joined": {"required": False}}

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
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
        return attrs


class UserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["full_name", "email", "role", "phone", "position", "documento", "is_active"]

    def validate_role(self, value):
        # Reenviar el rol que el usuario ya tiene no es un cambio de rol: un
        # Colaborador creado antes de pasar a Semilla se tiene que poder editar.
        if self.instance is not None and value == self.instance.role:
            return value
        return _validate_role_for_plan(self, value)


class MeSerializer(serializers.ModelSerializer):
    tenant_name = serializers.SerializerMethodField()
    farm_name = serializers.SerializerMethodField()
    nit = serializers.SerializerMethodField()
    company_direction = serializers.SerializerMethodField()
    avatar = serializers.ImageField(required=False, allow_null=True)
    is_trial_expired = serializers.BooleanField(read_only=True)
    days_remaining = serializers.SerializerMethodField()

    def get_tenant_name(self, obj):
        return obj.tenant.name if obj.tenant else ""

    def get_farm_name(self, obj):
        return obj.tenant.name if obj.tenant else ""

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
            "documento",
            "company_direction",
            "avatar",
            "is_active",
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
        ]
        read_only_fields = [
            "id",
            "code",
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
        required=False, allow_blank=True, allow_null=True, max_length=255
    )
    nit = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30)
    company_direction = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=255
    )
    nombre_legal = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=255
    )
