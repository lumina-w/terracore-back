import uuid

from accounts.models import User
from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from django.conf import settings
from django.db import models


class Sede(SyncFieldsMixin, models.Model):
    """Ubicación física de la operación (finca, sala, corral).

    CRUD del usuario con soft-delete (igual que Supplier): editable en campo,
    sincronizable offline y borrable sin romper los Animales que la referencian.
    """

    class Tipo(models.TextChoices):
        FINCA = "finca", "Finca"
        SALA = "sala", "Sala"
        CORRAL = "corral", "Corral"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="sedes"
    )
    nombre = models.CharField(max_length=255)
    tipo = models.CharField(
        max_length=20, choices=Tipo.choices, default=Tipo.FINCA
    )
    direccion = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "sedes"
        ordering = ["nombre"]
        unique_together = [("tenant", "nombre")]

    def __str__(self):
        return self.nombre


class UserSedePermission(models.Model):
    """Acceso de un usuario a una sede concreta.

    Modelo híbrido: el campo `role` existe en el schema desde ya para no migrar
    después, PERO en este bloque NO se usa para autorización. El rol efectivo
    sigue siendo `User.role` (global por usuario, Opción A). Este modelo solo
    controla A QUÉ sedes tiene acceso el usuario, no un rol distinto por sede.
    La activación de rol-por-sede es una decisión de producto futura.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="sede_permissions"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sede_permissions",
    )
    sede = models.ForeignKey(
        Sede, on_delete=models.CASCADE, related_name="user_permissions"
    )
    role = models.CharField(
        max_length=20,
        choices=User.Role.choices,
        default=User.Role.READONLY,
        help_text=(
            "Reservado: rol por sede. Todavía NO se usa para autorización; "
            "el rol efectivo es User.role (global)."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "user_sede_permissions"
        ordering = ["-created_at"]
        unique_together = [("user", "sede")]

    def __str__(self):
        return f"{self.user} @ {self.sede}"
