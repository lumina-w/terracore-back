import uuid

from django.db import models

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


class Animal(SyncFieldsMixin, models.Model):
    class Type(models.TextChoices):
        BOVINO = "bovino", "Bovino"
        PORCINO = "porcino", "Porcino"
        OVINO = "ovino", "Ovino"
        CAPRINO = "caprino", "Caprino"
        EQUINO = "equino", "Equino"
        AVICOLA = "avicola", "Aves"
        OTRO = "otro", "Otro"

    class HealthStatus(models.TextChoices):
        SANO = "sano", "Saludable"
        ENFERMO = "enfermo", "Enfermo"
        EN_TRATAMIENTO = "en_tratamiento", "En tratamiento"
        CUARENTENA = "cuarentena", "Cuarentena"
        FALLECIDO = "fallecido", "Fallecido"

    class Sex(models.TextChoices):
        MACHO = "macho", "Macho"
        HEMBRA = "hembra", "Hembra"

    class ExitReason(models.TextChoices):
        VENTA = "venta", "Venta"
        MUERTE = "muerte", "Muerte"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="animals")
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices)
    breed = models.CharField(max_length=100)
    # Obligatorio al crear (serializer); vacío en la base para los animales anteriores.
    sex = models.CharField(max_length=10, choices=Sex.choices, blank=True, default="")
    birth_date = models.DateField()
    weight_kg = models.DecimalField(max_digits=7, decimal_places=2)
    health_status = models.CharField(
        max_length=20, choices=HealthStatus.choices, default=HealthStatus.SANO
    )
    location = models.CharField(max_length=255, blank=False, null=False)
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="animals",
    )
    purchase_price = models.DecimalField(
        max_digits=12, decimal_places=2, help_text="Precio de adquisición del animal (COP)"
    )
    # Fecha en que el animal entró al hato (compra o nacimiento en la finca): el mes
    # en que su `purchase_price` cuenta como gasto "Compra de animales". Obligatoria
    # al crear (serializer); nullable en la base porque los animales anteriores no la
    # tienen y no hay migración de datos que la invente.
    acquired_at = models.DateField(
        null=True, blank=True, help_text="Fecha de adquisición del animal"
    )
    # Salida del hato. El animal NO se borra: sigue como fila con su historia y deja
    # de contar en el patrimonio. `sale_value` cuenta como ingreso en el mes de
    # `exited_at`. Los tres viajan juntos (los tres o ninguno): lo valida el serializer.
    exit_reason = models.CharField(  # noqa: DJ001
        max_length=10,
        choices=ExitReason.choices,
        null=True,
        blank=True,
        help_text="Motivo de salida del hato: venta, muerte u otro",
    )
    sale_value = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Valor de la venta (COP); 0 si la salida no es una venta",
    )
    exited_at = models.DateField(null=True, blank=True, help_text="Fecha de salida del hato")
    # Health the animal had before a death set it fallecido, so reverting that exit
    # gives it back instead of leaving a living animal marked dead.
    health_before_exit = models.CharField(
        max_length=20,
        choices=HealthStatus.choices,
        blank=True,
        default="",
        help_text="Estado de salud previo a una baja por muerte",
    )
    # Notes on the exit, any reason; required when the reason is "otro".
    exit_note = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Notas de la salida; obligatorias cuando el motivo es otro",
    )
    # null=True alongside default="" is a real anti-pattern, but changing it means a
    # migration plus a decision on existing NULL rows — out of scope for a lint cleanup.
    note = models.TextField(  # noqa: DJ001
        blank=True, null=True, default="", help_text="Observaciones del animal"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "animals"
        unique_together = [("tenant", "code")]
        ordering = ["-created_at"]
        indexes = [
            # Every queryset filters by tenant first, so a bare created_at
            # index would be too unselective to help the default ordering.
            models.Index(fields=["tenant", "-created_at"], name="animal_tenant_created_idx"),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def save(self, *args, **kwargs):
        if self.type:
            self.type = self.type.lower()
        super().save(*args, **kwargs)
