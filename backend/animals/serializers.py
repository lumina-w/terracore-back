import re
from decimal import Decimal

from rest_framework import serializers

from animals.models import Animal, format_animal_age
from core.fields import (
    PermittedFacilityField,
    RequiredFieldsOnCreateMixin,
    RequiredOnCreateCostField,
    RequiredOnCreateDateField,
    TenantScopedPrimaryKeyRelatedField,
)
from core.validators import validate_not_future
from facilities.services import ensure_facility_permitted

EXIT_FIELDS = ("exit_reason", "sale_value", "exited_at")
EXIT_SALE_VALUE_REQUIRED = (
    "El valor de venta es obligatorio cuando el animal sale del hato. "
    "Escribe 0 si no fue una venta."
)
EXIT_DATE_REQUIRED = "La fecha de salida es obligatoria cuando el animal sale del hato."
EXIT_REASON_REQUIRED = "Indica el motivo de salida del animal."
EXIT_ONLY_SALE_HAS_VALUE = "Solo una venta tiene valor de venta: escribe 0."
EXIT_NOTE_REQUIRED = "Describe el motivo de la salida cuando eliges Otro."
DEATH_ONLY_BY_EXIT = "Para registrar una muerte usa Dar de baja con el motivo Muerte."
ADMIN_ONLY_IMMUTABLE_FIELDS = (
    "code",
    "type",
    "species",
    "breed",
    "sex",
    "birth_date",
    "mother",
    "purchase_price",
    "acquired_at",
)
ADMIN_ONLY_IMMUTABLE_ERROR = (
    "Solo un administrador puede modificar este dato después de registrar el animal."
)


class PurposesField(serializers.ListField):
    """A list of purposes that also takes one spreadsheet cell, "leche, carne".

    The CSV and Excel imports read every cell as text, so a plain string is
    split on commas or semicolons before each value is checked.
    """

    def to_internal_value(self, data):
        if isinstance(data, str):
            data = [part.strip().lower() for part in re.split(r"[,;]", data) if part.strip()]
        return super().to_internal_value(data)


class AnimalSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    """Animal del hato.

    **Obligatorios al crear** (como la sede): `sex` (`macho` / `hembra`), `purposes` (al menos
    una finalidad productiva), `purchase_price` (costo de adquisición, 0 = sin costo) y
    `acquired_at` (la fecha de adquisición, el mes en que el precio cuenta como gasto
    "Compra de animales"). Los animales anteriores sin esos campos se leen y se editan sin
    mandarlos.

    **Salida del hato.** Un animal que se vende, muere o sale por otra razón no se
    borra: se edita (`PATCH`) con `exit_reason` (`venta` / `muerte` / `otro`),
    `sale_value` y `exited_at`, que viajan juntos. Con una salida, `sale_value` es
    obligatorio (0 si no es una venta) y solo una venta puede tener un valor mayor
    que 0; la venta cuenta como ingreso en el mes de `exited_at` y el animal deja
    de sumar al patrimonio. `muerte` además deja `health_status` en `fallecido`.
    Mandar `exit_reason: null` revierte la salida entera (limpia los tres campos).
    El borrado (`DELETE` o `deleted_at` en `/sync/`) sigue siendo el de un registro
    cargado por error y quita al animal de todas las cifras, también de la venta.
    """

    required_on_create = {"sex": "El sexo", "purposes": "La finalidad productiva"}
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    facility = PermittedFacilityField()
    purposes = PurposesField(
        child=serializers.ChoiceField(choices=Animal.Purpose.choices),
        required=False,
        allow_empty=True,
    )
    # The mother, set by a birth record: an animal of the same tenant.
    mother = TenantScopedPrimaryKeyRelatedField(
        queryset=Animal.objects.all(), required=False, allow_null=True
    )
    purchase_price = RequiredOnCreateCostField(label="El precio de compra")
    acquired_at = RequiredOnCreateDateField(
        message="La fecha de adquisición es obligatoria. Si nació en la finca, usa su fecha de nacimiento."
    )
    sale_value = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0"),
        required=False,
        allow_null=True,
        error_messages={"min_value": "El valor de venta no puede ser negativo."},
    )

    age = serializers.SerializerMethodField()

    class Meta:
        model = Animal
        fields = [
            "id",
            "code",
            "name",
            "type",
            "breed",
            "sex",
            "species",
            "purposes",
            "mother",
            "birth_date",
            "age",
            "weight_kg",
            "health_status",
            "location",
            "facility",
            "purchase_price",
            "acquired_at",
            "exit_reason",
            "sale_value",
            "exited_at",
            "exit_note",
            "health_before_exit",
            "note",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "age", "created_at", "version"]

    def get_age(self, obj):
        return format_animal_age(obj.birth_date) or obj.age

    def to_internal_value(self, data):
        # Un CSV con las columnas de salida vacías manda "" en un animal que sigue en
        # el hato: es "sin salida", no un valor inválido.
        if isinstance(data, dict) and not hasattr(data, "getlist"):
            blanks = [name for name in EXIT_FIELDS if data.get(name) == ""]
            if blanks:
                data = {**data, **dict.fromkeys(blanks)}
        return super().to_internal_value(data)

    def validate_birth_date(self, value):
        return validate_not_future(value, "La fecha de nacimiento")

    def validate_acquired_at(self, value):
        return validate_not_future(value, "La fecha de adquisición")

    def validate_exited_at(self, value):
        return validate_not_future(value, "La fecha de salida")

    def _merged(self, attrs, name):
        if name in attrs:
            return attrs[name]
        return getattr(self.instance, name, None) if self.instance is not None else None

    def validate_purposes(self, value):
        return list(dict.fromkeys(value))

    def validate(self, attrs):
        if self.instance is not None:
            request = self.context.get("request")
            user = getattr(request, "user", None)
            if request is not None and getattr(user, "role", None) != "admin":
                immutable_errors = {}
                for field in ADMIN_ONLY_IMMUTABLE_FIELDS:
                    if field not in attrs:
                        continue
                    current = getattr(self.instance, field)
                    if current is not None and current != "" and attrs[field] != current:
                        immutable_errors[field] = ADMIN_ONLY_IMMUTABLE_ERROR
                if immutable_errors:
                    raise serializers.ValidationError(immutable_errors)

        birth_date = self._merged(attrs, "birth_date")
        acquired_at = self._merged(attrs, "acquired_at")
        mother = attrs.get("mother")
        if mother is None and "mother" not in attrs and "facility" in attrs:
            mother = getattr(self.instance, "mother", None)
        if mother is not None:
            request = self.context.get("request")
            ensure_facility_permitted(request.user, mother.facility_id, allow_unassigned=False)
            facility = self._merged(attrs, "facility")
            if mother.facility_id is not None and mother.facility_id != getattr(
                facility, "pk", None
            ):
                raise serializers.ValidationError(
                    {"mother": "La madre debe pertenecer a la misma sede."}
                )
            if self.instance is not None and mother.pk == self.instance.pk:
                raise serializers.ValidationError({"mother": "Un animal no es su propia madre."})
            calf_type = self._merged(attrs, "type")
            if calf_type and mother.type != calf_type:
                raise serializers.ValidationError(
                    {"mother": f"{mother.code} no es del mismo tipo que la cría."}
                )
            if mother.sex and mother.sex != Animal.Sex.HEMBRA:
                raise serializers.ValidationError({"mother": f"{mother.code} no es hembra."})
            if birth_date and mother.birth_date and mother.birth_date >= birth_date:
                raise serializers.ValidationError(
                    {"mother": f"{mother.code} no puede haber nacido después de su cría."}
                )
        if birth_date and acquired_at and acquired_at < birth_date:
            raise serializers.ValidationError(
                {"acquired_at": "La fecha de adquisición no puede ser anterior al nacimiento."}
            )

        # A death is an exit (it leaves the herd and the counts), never just a health
        # status: "fallecido" only arrives with the reason "muerte". A record that is
        # already fallecido keeps it on any other edit.
        if attrs.get("health_status") == Animal.HealthStatus.FALLECIDO:
            already = (
                self.instance is not None
                and self.instance.health_status == Animal.HealthStatus.FALLECIDO
            )
            if not already and self._merged(attrs, "exit_reason") != Animal.ExitReason.MUERTE:
                raise serializers.ValidationError({"health_status": DEATH_ONLY_BY_EXIT})

        # Revertir la salida: `exit_reason: null` limpia los tres campos juntos, así
        # un cliente que reenvía el registro entero no los deja a medias.
        if "exit_reason" in attrs and attrs["exit_reason"] is None:
            attrs["sale_value"] = None
            attrs["exited_at"] = None
            attrs["exit_note"] = ""
            instance = self.instance
            if (
                instance is not None
                and instance.health_status == Animal.HealthStatus.FALLECIDO
                and instance.health_before_exit
                and attrs.get("health_status") in (None, Animal.HealthStatus.FALLECIDO)
            ):
                attrs["health_status"] = instance.health_before_exit
            attrs["health_before_exit"] = ""
            return attrs

        reason = self._merged(attrs, "exit_reason")
        sale_value = self._merged(attrs, "sale_value")
        exited_at = self._merged(attrs, "exited_at")
        if reason is None:
            if sale_value is not None or exited_at is not None:
                raise serializers.ValidationError({"exit_reason": EXIT_REASON_REQUIRED})
            return attrs

        errors = {}
        if exited_at is None:
            errors["exited_at"] = EXIT_DATE_REQUIRED
        elif acquired_at and exited_at < acquired_at:
            errors["exited_at"] = "La fecha de salida no puede ser anterior a la de adquisición."
        if sale_value is None:
            errors["sale_value"] = EXIT_SALE_VALUE_REQUIRED
        elif reason != Animal.ExitReason.VENTA and sale_value != 0:
            errors["sale_value"] = EXIT_ONLY_SALE_HAS_VALUE
        # Only checked when the exit itself is being written: editing the weight of
        # an animal that left as "otro" before the note existed must still save.
        touches_exit = "exit_reason" in attrs or "exit_note" in attrs
        exit_note = (self._merged(attrs, "exit_note") or "").strip()
        if touches_exit and reason == Animal.ExitReason.OTRO and not exit_note:
            errors["exit_note"] = EXIT_NOTE_REQUIRED
        if errors:
            raise serializers.ValidationError(errors)

        if touches_exit:
            attrs["exit_note"] = exit_note
        if reason == Animal.ExitReason.MUERTE:
            # Keep what it was, from the stored row first: a client cannot rewrite it.
            current = self.instance.health_status if self.instance is not None else None
            if current and current != Animal.HealthStatus.FALLECIDO:
                attrs["health_before_exit"] = current
            attrs["health_status"] = Animal.HealthStatus.FALLECIDO
        return attrs
