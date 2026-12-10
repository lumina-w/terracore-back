"""Registro de actividad: eventos sueltos y por lotes.

Cada cambio de un módulo llega aquí desde `notifications/signals.py`. Fuera de un
lote el evento se notifica en el acto. Dentro de `activity_batch()` (una
importación CSV, un push de `/sync/`) los eventos se acumulan y al salir se
resumen en una sola entrada por modelo, verbo y sede, o, con `import_module`, en
una sola entrada de importación CSV con lo creado y lo actualizado. Así importar
300 filas no deja 300 notificaciones.

Cada evento lleva su `facility_id` (la sede del registro, o `TENANT_WIDE`): de ahí
sale quién lo recibe (`notify_admins`). Por eso la sede es parte del grupo: un
resumen lista los registros por nombre, y mezclar sedes se los mostraría a quien
solo puede ver una.

Una alerta (`emit(..., alert=True)`, hoy el stock bajo de un insumo) no es
actividad que se resuma: dentro de un lote espera igual a que termine, para que
un registro deshecho no deje la suya, pero sale una por registro, con su propio
texto, y no cuenta como fila creada ni actualizada.
"""

import logging
import threading
from contextlib import contextmanager

from notifications.models import TENANT_WIDE, Notification, notify_admins

logger = logging.getLogger(__name__)

_state = threading.local()

_PAST = {"created": "creó", "updated": "actualizó", "deleted": "eliminó"}
_MAX_ITEMS = 20


def current_batch():
    return getattr(_state, "batch", None)


def actor_name(actor):
    return getattr(actor, "full_name", "") or getattr(actor, "email", "") or "Alguien"


class _Event:
    __slots__ = (
        "tenant",
        "actor",
        "key",
        "verb",
        "plural",
        "ntype",
        "kwargs",
        "label",
        "facility_id",
        "alert",
    )

    def __init__(
        self, tenant, actor, key, verb, plural, ntype, kwargs, label, facility_id, alert=False
    ):
        self.tenant = tenant
        self.actor = actor
        self.key = key
        self.verb = verb
        self.plural = plural
        self.ntype = ntype
        self.kwargs = kwargs
        self.label = label
        self.facility_id = facility_id
        self.alert = alert


class ActivityBatch:
    def __init__(self, import_module=None):
        self.import_module = import_module
        self.events = []

    def mark(self):
        return len(self.events)

    def discard_since(self, mark):
        del self.events[mark:]

    def add(self, event):
        self.events.append(event)

    def flush(self):
        pending, self.events = self.events, []
        events = [ev for ev in pending if not ev.alert]
        if events and self.import_module:
            self._flush_import(events)
        elif events:
            self._flush_grouped(events)
        # Las alertas van después del resumen y una por una: cada una habla de
        # un registro que pide atención, no de cuántos se tocaron.
        for ev in pending:
            if ev.alert:
                notify_admins(**ev.kwargs)

    def _flush_import(self, events):
        by_actor = {}
        for ev in events:
            if ev.actor is None:
                continue
            by_actor.setdefault((ev.tenant.pk, ev.actor.pk), []).append(ev)
        for evs in by_actor.values():
            created = sum(1 for e in evs if e.verb == "created")
            updated = sum(1 for e in evs if e.verb == "updated")
            if not created and not updated:
                continue
            log_csv_import(
                evs[0].tenant,
                evs[0].actor,
                self.import_module,
                created=created,
                updated=updated,
            )

    def _flush_grouped(self, events):
        groups = {}
        for ev in events:
            gk = (
                ev.tenant.pk,
                ev.actor.pk if ev.actor else None,
                ev.key,
                ev.verb,
                ev.facility_id,
            )
            groups.setdefault(gk, []).append(ev)
        for evs in groups.values():
            if len(evs) == 1:
                notify_admins(**evs[0].kwargs)
                continue
            first = evs[0]
            n = len(evs)
            past = _PAST[first.verb]
            items = [e.label for e in evs[:_MAX_ITEMS]]
            shown = ", ".join(items)
            more = f" y {n - _MAX_ITEMS} más" if n > _MAX_ITEMS else ""
            notify_admins(
                tenant=first.tenant,
                actor=first.actor,
                ntype=first.ntype,
                titulo=f"{n} {first.plural} {_past_participle(first.verb)}",
                message=f"{actor_name(first.actor)} {past} {n} {first.plural}: {shown}{more}",
                metadata={
                    "model": first.key,
                    "agrupado": True,
                    "cantidad": n,
                    "items": items,
                },
                facility_id=first.facility_id,
            )


def _past_participle(verb):
    return {"created": "registrados", "updated": "actualizados", "deleted": "eliminados"}[verb]


@contextmanager
def activity_batch(import_module=None):
    """Acumula los eventos del bloque y los resume al terminar bien.

    Si el bloque lanza, se descartan: lo que hizo se deshace con la transacción y
    no debe quedar un registro de algo que no pasó. Anidado, usa el lote de
    afuera.
    """
    outer = current_batch()
    if outer is not None:
        yield outer
        return
    batch = ActivityBatch(import_module)
    _state.batch = batch
    try:
        yield batch
    except BaseException:
        _state.batch = None
        batch.events = []
        raise
    _state.batch = None
    try:
        batch.flush()
    except Exception:
        logger.exception("No se pudo registrar la actividad del lote")


def emit(tenant, actor, key, verb, plural, ntype, label, *, facility_id, alert=False, **kwargs):
    """Notifica el evento, o lo acumula si hay un lote abierto.

    `facility_id` es obligatorio, como en `notify_admins`: la sede del registro
    (`None` si no tiene) o `TENANT_WIDE` si el evento no es de un registro con sede.

    `alert=True` marca una alerta: en un lote no se resume ni se cuenta, sale tal
    cual al terminar (ver el encabezado del módulo).
    """
    kwargs.update(tenant=tenant, actor=actor, ntype=ntype, facility_id=facility_id)
    batch = current_batch()
    if batch is not None:
        batch.add(
            _Event(tenant, actor, key, verb, plural, ntype, kwargs, label, facility_id, alert)
        )
        return
    notify_admins(**kwargs)


def log_csv_import(tenant, actor, module, *, created=0, updated=0, row_count=None):
    """Una entrada resumen por importación CSV (`csv_import_request`).

    Es de todo el tenant (`TENANT_WIDE`): solo trae el módulo y cuántas filas, no
    qué registros ni de qué sede.
    """
    from notifications.labels import MODULE_LABELS

    label = MODULE_LABELS.get(module, module)
    total = row_count if row_count is not None else created + updated
    parts = []
    if created:
        parts.append(f"{created} creados")
    if updated:
        parts.append(f"{updated} actualizados")
    detail = f" ({', '.join(parts)})" if parts else ""
    return notify_admins(
        tenant=tenant,
        actor=actor,
        ntype=Notification.Type.CSV_IMPORT_REQUEST,
        titulo=f"Importación CSV: {label}",
        message=f"{actor_name(actor)} importó {total} registros en {label}{detail}",
        metadata={
            "action": "importacion",
            "module": module,
            "row_count": total,
            "created": created,
            "updated": updated,
            "source": "server",
        },
        facility_id=TENANT_WIDE,
    )
