"""Alcance por sede: el filtro `?facility=` que pide el cliente y el que impone
`UserFacilityPermission`. Compartido por listados, dashboard y finanzas."""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.mixins import next_version
from facilities.models import Facility, UserFacilityPermission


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

    El rol admin nunca está restringido. Para el resto, sin ningún
    `UserFacilityPermission` el usuario ve el consolidado del tenant,
    que es como funcionó siempre y sigue siendo el caso normal. Los permisos son
    una restricción que se activa al asignar el primero: quien tiene uno ve solo
    esas sedes.

    La restricción no se deshace al retirar accesos: `User.facility_access_restricted`
    queda encendido con el primer permiso, así que un usuario acotado al que se le
    quita su última sede recibe un conjunto vacío (no ve ninguna sede) en vez de
    `None` (verlo todo). Falla cerrado.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    # El admin del tenant ve y escribe en todas sus sedes, también en la que
    # acaba de crear, sin que nadie le asigne acceso. Un `UserFacilityPermission`
    # suyo (por ejemplo uno creado a mano) no lo acota: si lo hiciera, la
    # primera fila lo dejaría sin las demás sedes y sin el histórico de finanzas.
    if getattr(user, "role", None) == "admin":
        return None
    ids = set(
        UserFacilityPermission.objects.filter(user=user).values_list("facility_id", flat=True)
    )
    if ids:
        return ids
    if getattr(user, "facility_access_restricted", False):
        return set()
    return None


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
    acotado no puede crear ni mover un registro a una sede que no ve. Sin
    restricción (`permitted_facility_ids` da `None`) no se comprueba nada.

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


def drop_facility_permissions(facility):
    """Quita los accesos por usuario (`UserFacilityPermission`) de una sede que se
    elimina.

    Una sede con borrado suave conserva sus filas (el `CASCADE` solo corre en un
    borrado real) y la pantalla de accesos, que lista sedes vivas, no tenía cómo
    quitarlas. Retirarlas no le abre nada a nadie: el usuario sigue acotado
    (`User.facility_access_restricted`) y, si era su única sede, queda sin ninguna.
    """
    for permission in UserFacilityPermission.objects.filter(facility=facility):
        permission.delete()


def delete_facility(facility):
    """Borrado suave de una sede junto con sus accesos por usuario, en una sola
    transacción. Lo usa el `DELETE` de REST; el push de `/sync/` llama a
    `drop_facility_permissions` desde su propia transacción."""
    with transaction.atomic():
        drop_facility_permissions(facility)
        facility.soft_delete()


FACILITY_DELETED_MSG = "Esa sede fue eliminada. Elige otra sede."

FACILITY_REQUIRED_MSG = (
    "Selecciona una sede para guardar este registro. "
    "Si todavía no tienes una, crea tu primera sede en Sedes."
)
FACILITY_REQUIRED_CODE = "facility_required"


def apply_import_facility(records, default_facility):
    """Rellena `facility` en cada fila de un importe que no la trae.

    Un archivo CSV no suele tener columna de sede, así que el cliente manda la sede
    elegida una sola vez (`facility` en la raíz del cuerpo) y aquí se copia a las
    filas que no la traen. Una fila con su propia sede la conserva. La sede sigue
    pasando por `PermittedFacilityField`: tenant, permisos y borrado suave se
    validan por fila, y sin sede ni en la fila ni en la raíz la fila se rechaza con
    `facility_required`.

    Devuelve copias: no muta `request.data`. Lo que no es un dict se deja tal cual
    para que el serializer lo rechace como siempre.
    """
    if not default_facility:
        return records
    out = []
    for record in records:
        if isinstance(record, dict) and not record.get("facility"):
            record = {**record, "facility": default_facility}
        out.append(record)
    return out


def ensure_facility_not_deleted(facility, current_facility_id=None):
    """Rechaza una escritura hacia una sede con borrado suave (`deleted_at`).

    Las lecturas ya la tratan como inexistente: `?facility=` responde 400 "Sede no
    encontrada." y `GET /facilities/` no la lista. Escribir contra ella dejaba un
    registro huérfano, fuera de cualquier vista por sede, así que crear o mover un
    registro a una sede eliminada es un 400 por campo (`errors.facility`).

    `current_facility_id` es la sede que el registro ya tiene al editarlo. Borrar
    una sede no toca los registros que la usan (el borrado suave no dispara el
    `PROTECT` del FK), y un cliente que reenvía el registro entero, como un PUT o
    el outbox de `/sync/`, manda de vuelta la misma sede. Eso no es elegirla de
    nuevo, así que se admite: de lo contrario el registro quedaría imposible de
    editar hasta que alguien lo mueva a otra sede.

    Levanta un `ValidationError` con código `facility_deleted`, distinto del
    `invalid` genérico que los importes CSV reescriben (mismo motivo que
    `facility_not_permitted`).
    """
    if facility.deleted_at is None or facility.pk == current_facility_id:
        return
    raise ValidationError(FACILITY_DELETED_MSG, code="facility_deleted")


DUPLICATE_NAME_MSG = "Ya existe una sede con este nombre. Usa otro nombre."


def save_facility(serializer, **extra):
    """Guarda la sede (alta o edición) y convierte un nombre repetido en un 400.

    El nombre es único por tenant solo entre las sedes vigentes
    (`facility_tenant_name_live_uniq`, parcial sobre `deleted_at IS NULL`): el de
    una sede borrada con borrado suave se puede reutilizar, así que el único
    choque posible es con otra sede que sí aparece en el listado.

    El `atomic` abre un savepoint: en PostgreSQL un IntegrityError deja abortada
    la transacción en curso y la vista no podría seguir usando la conexión.
    """
    try:
        with transaction.atomic():
            return serializer.save(**extra)
    except IntegrityError:
        raise ValidationError({"name": DUPLICATE_NAME_MSG}) from None


def rename_location(location, new_name):
    """Rename a catalog place and the same text (case-insensitive, same facility)
    everywhere it is written: animals and their location history, crops,
    supplies, production batches and health events. With `.update()`, never
    `.save()`: `Animal.save()` would log the rename as a move to a new place."""
    from animals.models import Animal, AnimalLocation
    from crops.models import Crop
    from health.models import VaccineRecord
    from inventory.models import Supply
    from production.models import ProductionBatch

    old = location.name
    new_name = new_name.strip()
    if old == new_name:
        return location
    scope = {"tenant_id": location.tenant_id, "location__iexact": old}
    with transaction.atomic():
        for model in (Animal, AnimalLocation, Crop, Supply, ProductionBatch, VaccineRecord):
            model.objects.filter(facility_id=location.facility_id, **scope).update(
                location=new_name
            )
        location.name = new_name
    return location


def move_location(location, new_facility):
    """Move a catalog place to another facility of the tenant, and with it every
    live record of the old facility written with that place (case-insensitive):
    animals, crops, supplies and production batches. Animals are saved one by one
    so `Animal.save()` logs the move in their location history from today; past
    history entries and health events keep the facility they had on their date."""
    from animals.models import Animal
    from crops.models import Crop
    from inventory.models import Supply
    from production.models import ProductionBatch

    if new_facility.pk == location.facility_id:
        return location
    scope = {
        "tenant_id": location.tenant_id,
        "facility_id": location.facility_id,
        "location__iexact": location.name,
        "deleted_at__isnull": True,
    }
    # `.update()` skips `auto_now`: `updated_at` is set by hand so the next
    # `/sync/` pull brings the moved records to every device.
    stamp = {"facility": new_facility, "version": next_version(), "updated_at": timezone.now()}
    with transaction.atomic():
        for animal in Animal.objects.filter(**scope):
            animal.facility = new_facility
            animal.version += 1
            animal.save()
        for model in (Crop, Supply, ProductionBatch):
            model.objects.filter(**scope).update(**stamp)
        location.facility = new_facility
    return location


def apply_location_change(location, name=None, facility=None):
    """Rename first (in the facility the records are in), then move."""
    if name and name.strip() != location.name:
        rename_location(location, name)
    if facility is not None and facility.pk != location.facility_id:
        move_location(location, facility)


def save_location(serializer, **extra):
    """Create, rename or move a place of the catalog. A name already used by
    another live place of the target facility (any case) is a field error, not a 500."""
    instance = serializer.instance
    data = serializer.validated_data
    try:
        with transaction.atomic():
            if instance is not None:
                apply_location_change(instance, data.get("name"), data.get("facility"))
            return serializer.save(**extra)
    except IntegrityError:
        raise ValidationError(
            {"name": ["Ya existe una ubicación con ese nombre en esta sede."]}
        ) from None
