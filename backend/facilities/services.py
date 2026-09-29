"""Alcance por sede: el filtro `?facility=` que pide el cliente y el que impone
`UserFacilityPermission`. Compartido por listados, dashboard y finanzas."""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework.exceptions import ValidationError

from .models import Facility, UserFacilityPermission


def resolve_facility(tenant, params, key="facility"):
    """
    Devuelve la Facility del parámetro `?facility=`, o None si no viene.

    Sin parámetro la vista responde consolidado (todas las sedes), que es el
    comportamiento histórico. Con parámetro, la sede se valida contra el tenant
    del request: un id de otro tenant o inexistente es un 400, nunca un
    resultado vacío silencioso que se leería como "esta sede no tiene datos".
    """
    raw = params.get(key)
    if not raw:
        return None

    try:
        return Facility.objects.for_tenant(tenant).filter(deleted_at__isnull=True).get(pk=raw)
    except Facility.DoesNotExist, DjangoValidationError, ValueError:
        raise ValidationError({"detail": "Sede no encontrada."}) from None


def permitted_facility_ids(user):
    """Sedes a las que el usuario está restringido, o `None` si no lo está.

    Sin ningún `UserFacilityPermission` el usuario ve el consolidado del tenant,
    que es como funcionó siempre y sigue siendo el caso normal. Los permisos son
    una restricción que se activa al asignar el primero: quien tiene uno ve solo
    esas sedes.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    ids = set(
        UserFacilityPermission.objects.filter(user=user).values_list("facility_id", flat=True)
    )
    return ids or None


def scope_to_permitted_facilities(qs, user, field="facility"):
    """Recorta un queryset a las sedes que el usuario tiene permitidas.

    `field` es la ruta hasta la sede desde el modelo del queryset, porque no
    todos la guardan directamente: la vacuna la hereda del animal
    (`animal__facility`) y el costo de lote, del lote (`batch__facility`).

    Los registros sin sede quedan fuera para un usuario restringido. Es
    deliberado y va en la misma dirección que `?facility=`: un registro sin sede
    pertenece al consolidado, y el consolidado es justo lo que este usuario no
    tiene. Falla cerrado.
    """
    ids = permitted_facility_ids(user)
    if ids is None:
        return qs
    return qs.filter(**{f"{field}__in": ids})


FACILITY_NOT_PERMITTED_MSG = "No tienes acceso a esta sede."
ANIMAL_FACILITY_NOT_PERMITTED_MSG = "No tienes acceso a la sede de este animal."


def ensure_facility_permitted(
    user, facility_id, message=FACILITY_NOT_PERMITTED_MSG, *, allow_unassigned=True
):
    """Rechaza la escritura si `facility_id` no es una sede permitida del usuario.

    Es el equivalente de escritura de `scope_to_permitted_facilities`: un usuario
    acotado no puede crear ni mover un registro a una sede que no ve. Sin filas de
    `UserFacilityPermission` no hay restricción y no se comprueba nada.

    `allow_unassigned` decide qué pasa con `facility_id=None`:

    - `True` (por defecto, para el campo `facility` de un registro): crear o dejar
      un registro sin sede se admite, igual que en `/sync/`. Queda en el
      consolidado, que un usuario acotado no ve, pero no toca datos de ninguna
      otra sede.
    - `False` (para referencias a un registro que ya existe, como el animal de una
      vacuna): un registro sin sede es del consolidado y este usuario no lo ve,
      así que no puede escribir sobre él. Es la misma regla de las lecturas.

    Levanta un `ValidationError` con código `facility_not_permitted`. Ese código
    distingue este rechazo del `invalid` genérico en los importes CSV, que le dan
    un texto propio a los `invalid`.
    """
    ids = permitted_facility_ids(user)
    if ids is None:
        return
    if facility_id is None and allow_unassigned:
        return
    if facility_id not in ids:
        raise ValidationError(message, code="facility_not_permitted")


DUPLICATE_NAME_MSG = "Ya existe una sede con este nombre. Usa otro nombre."
DELETED_DUPLICATE_NAME_MSG = (
    "Ya existe una sede eliminada con este nombre. Usa otro nombre para esta sede."
)


def save_facility(serializer, **extra):
    """Guarda la sede (alta o edición) y convierte un nombre repetido en un 400.

    `unique_together = (tenant, name)` es la única restricción de la tabla y
    también cubre las sedes con borrado suave, que el listado ya no muestra. Por
    eso el mensaje distingue ese caso: sin él, el admin no encuentra la sede con
    la que choca.

    El `atomic` abre un savepoint: en PostgreSQL un IntegrityError deja abortada
    la transacción en curso, y la consulta del mensaje fallaría sin él.
    """
    try:
        with transaction.atomic():
            return serializer.save(**extra)
    except IntegrityError:
        instance = serializer.instance
        tenant = extra.get("tenant") or instance.tenant
        name = serializer.validated_data.get("name", getattr(instance, "name", None))
        deleted = (
            Facility.objects.for_tenant(tenant).filter(name=name, deleted_at__isnull=False).exists()
        )
        msg = DELETED_DUPLICATE_NAME_MSG if deleted else DUPLICATE_NAME_MSG
        raise ValidationError({"name": msg}) from None
