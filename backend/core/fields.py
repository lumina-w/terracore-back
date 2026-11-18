from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers
from rest_framework.fields import empty

from facilities.models import Facility
from facilities.services import (
    FACILITY_REQUIRED_CODE,
    FACILITY_REQUIRED_MSG,
    ensure_facility_not_deleted,
    ensure_facility_permitted,
)


class TenantScopedPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """
    PrimaryKeyRelatedField que solo resuelve objetos del tenant del request.

    Un PrimaryKeyRelatedField normal resuelve contra `Model.objects.all()`, así
    que el aislamiento entre tenants queda dependiendo de que alguien acuerde
    escribir el `validate_<campo>` correspondiente. Olvidarlo al añadir una FK
    abre un IDOR silencioso. Aquí el filtro es el comportamiento por defecto:
    un pk de otro tenant simplemente no existe.

    Falla cerrado: sin tenant en el request no resuelve nada.
    """

    def get_queryset(self):
        queryset = super().get_queryset()
        tenant = getattr(self.context.get("request"), "tenant", None)
        if tenant is None:
            return queryset.none()
        return queryset.filter(tenant=tenant)


class PermittedFacilityField(TenantScopedPrimaryKeyRelatedField):
    """FK `facility` de una escritura: del tenant y dentro de las sedes del usuario.

    `TenantScopedPrimaryKeyRelatedField` solo aísla por tenant, así que un usuario
    acotado por `UserFacilityPermission` podía crear o mover un registro a otra
    sede de su mismo tenant. Este campo suma esa regla a la de tenant: una sede
    fuera de las permitidas es un 400 por campo (`errors.facility`).

    Qué sedes cuentan como permitidas lo decide
    `facilities.services.ensure_facility_permitted`; aquí solo se aplica. Un usuario
    sin filas de permiso no tiene restricción de sede.

    **La sede es obligatoria al crear.** Sin sede (`null` o campo ausente) un alta
    es un 400 por campo (`errors.facility`, código `facility_required`): ningún
    módulo crea registros sin sede, ni por REST, ni por importe CSV, ni por el push
    de `/sync/` (sus serializers heredan este campo). La regla es solo de escritura
    nueva: un registro anterior sin sede sigue legible y editable sin mandarla,
    así que no se rompen datos existentes. Quitarle la sede a un registro que ya la
    tiene también se rechaza; uno que nunca la tuvo puede seguir sin ella.

    Una sede con borrado suave se rechaza al crear o al cambiar la sede del
    registro, igual que las lecturas con `?facility=` (ver
    `ensure_facility_not_deleted`). Reenviar la misma sede que el registro ya
    tiene se admite aunque se haya borrado, para no bloquear un PUT del registro
    entero. La regla de permiso corre primero: quien no tiene una sede no se
    entera de si está borrada.

    Como los `*SyncWriteSerializer` heredan de los serializers REST, la misma
    regla corre también en el push de `/sync/`.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("queryset", Facility.objects.all())
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_null", True)
        super().__init__(**kwargs)

    def validate_empty_values(self, data):
        if data is empty or data is None:
            current = self._current_facility_id()
            creating = getattr(self.parent, "instance", None) is None
            if creating or (data is None and current is not None):
                raise serializers.ValidationError(
                    FACILITY_REQUIRED_MSG, code=FACILITY_REQUIRED_CODE
                )
        return super().validate_empty_values(data)

    def to_internal_value(self, data):
        facility = super().to_internal_value(data)
        user = getattr(self.context.get("request"), "user", None)
        ensure_facility_permitted(user, facility.pk)
        ensure_facility_not_deleted(facility, self._current_facility_id())
        return facility

    def _current_facility_id(self):
        """La sede que el registro en edición ya tiene, o `None` al crear.

        Se lee del serializer que declara el campo: en un serializer anidado o de
        lista no hay una instancia propia y la regla queda estricta.
        """
        instance = getattr(self.parent, "instance", None)
        return getattr(instance, f"{self.source}_id", None)


class _RequiredOnCreateMixin:
    """Un campo que es obligatorio al **crear** y opcional al editar.

    Mismo enfoque que la sede obligatoria (`PermittedFacilityField`): sin valor
    (vacío, `null` o ausente) un alta es un 400 por campo (`errors.<campo>`,
    código `required`), ya sea por REST, por importe CSV o por el push de
    `/sync/` (sus serializers heredan el campo). La regla es solo de escritura
    nueva, para no romper datos existentes: un registro anterior con el campo en
    `null` sigue legible y editable sin mandarlo. Quitarle el valor a un registro
    que ya lo tiene también se rechaza; uno que nunca lo tuvo puede seguir sin él.
    La columna sigue siendo nullable: no hay migración de datos.
    """

    required_message = "Este campo es obligatorio."

    def validate_empty_values(self, data):
        if data == "":
            data = None
        if data is empty or data is None:
            instance = getattr(self.parent, "instance", None)
            creating = instance is None
            current = None if creating else getattr(instance, self.source, None)
            if creating or (data is None and current is not None):
                raise serializers.ValidationError(self.required_message, code="required")
        return super().validate_empty_values(data)


class RequiredOnCreateCostField(_RequiredOnCreateMixin, serializers.DecimalField):
    """Costo en COP obligatorio al crear. El `0` es válido y significa "sin
    costo"; un valor negativo se rechaza siempre.

    `label` es el sustantivo con artículo que usan los mensajes ("El costo de
    siembra").
    """

    def __init__(self, label, **kwargs):
        self.required_message = f"{label} es obligatorio. Escribe 0 si no tuvo costo."
        kwargs.setdefault("max_digits", 12)
        kwargs.setdefault("decimal_places", 2)
        kwargs.setdefault("min_value", Decimal("0"))
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_null", True)
        error_messages = kwargs.pop("error_messages", {})
        error_messages.setdefault("min_value", f"{label} no puede ser negativo.")
        super().__init__(error_messages=error_messages, **kwargs)


class RequiredOnCreateDateField(_RequiredOnCreateMixin, serializers.DateField):
    """Fecha obligatoria al crear (mensaje propio en `message`)."""

    def __init__(self, message, **kwargs):
        self.required_message = message
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_null", True)
        super().__init__(**kwargs)


def _is_blank(value):
    return (
        value is None
        or (isinstance(value, str) and not value.strip())
        or (isinstance(value, (list, tuple, set, dict)) and len(value) == 0)
    )


class RequiredFieldsOnCreateMixin:
    """Campos de negocio que un alta tiene que traer, y que un update no pierde.

    Todos los campos que el usuario llena en un módulo son obligatorios al
    **crear**, salvo las notas y los vínculos opcionales por diseño. Es el mismo
    enfoque que la sede y los costos obligatorios: la regla corre en el
    serializer, así que vale por REST, por importe (CSV o Excel) y por el push de
    `/sync/` (sus serializers heredan). Vacío, `null` o ausente es un `400` por
    campo (`errors.<campo>`, código `required`); el `0` es un valor válido.

    Se declara en el serializer con `required_on_create = {campo: "El nombre"}`
    (el texto es el sustantivo con artículo que usa el mensaje). Solo cubre los
    campos que el modelo deja opcionales (`blank=True`, `null=True` o con
    `default`): los demás ya son obligatorios por el propio `ModelSerializer`.

    Solo es escritura nueva, para no romper datos existentes: un registro anterior
    con el campo vacío se lee y se edita sin mandarlo. Vaciar un campo que el
    registro ya tiene sí se rechaza. Las columnas siguen siendo nullable, sin
    migración de datos. Va antes de `ModelSerializer` en la herencia.
    """

    required_on_create: dict = {}

    def _missing_required(self, data):
        if not isinstance(data, Mapping):
            return {}
        instance = self.instance
        missing = {}
        for name, label in self.required_on_create.items():
            if instance is None:
                absent = _is_blank(data.get(name))
            else:
                absent = name in data and _is_blank(data.get(name))
                absent = absent and not _is_blank(getattr(instance, name, None))
            if absent:
                missing[name] = [
                    serializers.ErrorDetail(
                        f"Campo obligatorio: {label[:1].lower()}{label[1:]}.", code="required"
                    )
                ]
        return missing

    def to_internal_value(self, data):
        missing = self._missing_required(data)
        try:
            value = super().to_internal_value(data)
        except serializers.ValidationError as exc:
            if not missing:
                raise
            detail = dict(exc.detail) if isinstance(exc.detail, dict) else {}
            for name, errors in missing.items():
                detail[name] = errors
            raise serializers.ValidationError(detail) from None
        if missing:
            raise serializers.ValidationError(missing)
        return value
