import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from accounts.models import User
from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager


class Facility(SyncFieldsMixin, models.Model):
    """Ubicación física de la operación (finca, sala, corral).

    CRUD del usuario con soft-delete (igual que Supplier): editable en campo,
    sincronizable offline y borrable sin romper los Animales que la referencian.
    """

    class Type(models.TextChoices):
        FARM = "farm", "Finca"
        ROOM = "room", "Sala"
        PEN = "pen", "Corral"
        OTHER = "other", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="facilities")
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices, default=Type.FARM)
    address = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "facilities"
        ordering = ["name"]
        constraints = [
            # Solo las sedes vigentes reservan su nombre: el de una borrada
            # (borrado suave, `deleted_at`) se puede volver a usar.
            models.UniqueConstraint(
                fields=["tenant", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="facility_tenant_name_live_uniq",
            ),
        ]

    def __str__(self):
        return self.name


class Location(SyncFieldsMixin, models.Model):
    """A place inside a facility (Potrero 1, Gallinero 2, Bodega). Animals, crops,
    supplies and production batches keep the place as text; the catalog is the
    list the forms offer, and renaming an entry renames that text everywhere
    (`facilities.services.rename_location`)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="locations")
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name="locations")
    name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "facility_locations"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                "facility",
                condition=models.Q(deleted_at__isnull=True),
                name="location_facility_name_live_uniq",
            ),
        ]

    def __str__(self):
        return self.name


class UserFacilityPermission(models.Model):
    """Acceso de un usuario a una sede concreta.

    Modelo híbrido: el campo `role` existe en el schema desde ya para no migrar
    después, PERO en este bloque NO se usa para autorización. El rol efectivo
    sigue siendo `User.role` (global por usuario, Opción A). Este modelo solo
    controla A QUÉ sedes tiene acceso el usuario, no un rol distinto por sede.
    La activación de rol-por-sede es una decisión de producto futura.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="facility_permissions"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="facility_permissions",
    )
    facility = models.ForeignKey(
        Facility, on_delete=models.CASCADE, related_name="user_permissions"
    )
    role = models.CharField(
        max_length=20,
        choices=User.Role.choices,
        default=User.Role.READONLY,
        help_text=(
            "Reservado: rol por sede. El rol efectivo sigue siendo User.role "
            "(global). Lo que sí autoriza es la existencia de la fila: tener "
            "algún UserFacilityPermission limita al usuario a esas sedes en "
            "todos los listados (facilities.services.scope_to_permitted_facilities)."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "user_facility_permissions"
        ordering = ["-created_at"]
        unique_together = [("user", "facility")]

    def __str__(self):
        return f"{self.user} @ {self.facility}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # El primer acceso por sede vuelve al usuario "acotado" para siempre: al
        # retirarle la última sede no debe volver a ver todo el tenant
        # (`facilities.services.permitted_facility_ids`). Se marca por `update()`
        # para no pisar otros campos del usuario ni disparar sus señales.
        User.objects.filter(pk=self.user_id, facility_access_restricted=False).update(
            facility_access_restricted=True
        )
        self.user.facility_access_restricted = True
