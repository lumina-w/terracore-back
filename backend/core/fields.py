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
