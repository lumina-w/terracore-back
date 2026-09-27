from django.db import models
from django.db.models import F
from django.utils import timezone


def next_version():
    """`version + 1` resuelto dentro del propio UPDATE.

    Dos updates simultáneos de la misma fila suben uno cada uno: la base suma
    sobre el valor que tiene al escribir, no sobre el que leyó la vista. Django
    devuelve el valor resultante al guardar (`RETURNING`), así que la instancia,
    y la respuesta que se serializa de ella, ya traen el número nuevo.
    """
    return F("version") + 1


class SyncFieldsMixin(models.Model):
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True

    def soft_delete(self):
        self.deleted_at = timezone.now()
        self.version += 1
        self.save(update_fields=["deleted_at", "version", "updated_at"])


class VersionedUpdateMixin:
    """ViewSet de un modelo con `SyncFieldsMixin`: cada PUT/PATCH sube `version`
    en 1, igual que un update que entra por el push de `/sync/`.

    `/sync/` detecta un conflicto cuando la `version` que manda el cliente es
    menor que la del servidor. Si un update por REST no la subiera, un cliente
    offline con una copia vieja de la fila la pisaría sin conflicto. El push no
    pasa por aquí (fija `version` él mismo en `sync/services.py`), así que no
    sube dos veces.

    Un ViewSet que reescribe `perform_update` llama a `super().perform_update()`
    o guarda con `version=next_version()`.
    """

    def perform_update(self, serializer):
        serializer.save(version=next_version())
