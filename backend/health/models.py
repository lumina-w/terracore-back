import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from animals.models import Animal
from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager


class Vacuna(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="vacunas")
    nombre = models.CharField(max_length=255)
    descripcion = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "vacunas"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class RegistroVacunacion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="registros_vacunacion"
    )
    animal = models.ForeignKey(
        Animal, on_delete=models.CASCADE, related_name="registros_vacunacion"
    )
    vacuna = models.ForeignKey(
        Vacuna, on_delete=models.PROTECT, related_name="registros_vacunacion"
    )
    fecha_aplicacion = models.DateField()
    lote = models.CharField(max_length=100, blank=True, default="")
    observaciones = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "registros_vacunacion"
        ordering = ["-fecha_aplicacion"]

    def __str__(self):
        return f"{self.vacuna} — {self.animal} — {self.fecha_aplicacion}"


class DosisVacunacion(models.Model):
    class TipoDosis(models.TextChoices):
        PRIMERA = "primera", "Primera dosis"
        REFUERZO = "refuerzo", "Refuerzo"
        ANUAL = "anual", "Anual"
        OTRO = "otro", "Otro"

    class Estado(models.TextChoices):
        PROGRAMADA = "programada", "Programada"
        APLICADA = "aplicada", "Aplicada"
        CANCELADA = "cancelada", "Cancelada"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="dosis_vacunacion")
    animal = models.ForeignKey(Animal, on_delete=models.CASCADE, related_name="dosis_vacunacion")
    vacuna = models.ForeignKey(Vacuna, on_delete=models.PROTECT, related_name="dosis_vacunacion")
    fecha_programada = models.DateField()
    tipo_dosis = models.CharField(
        max_length=20, choices=TipoDosis.choices, default=TipoDosis.PRIMERA
    )
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.PROGRAMADA)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "dosis_vacunacion"
        ordering = ["fecha_programada"]

    def __str__(self):
        return f"{self.vacuna} — {self.animal} — {self.fecha_programada}"


class VaccineRecord(SyncFieldsMixin, models.Model):
    class Result(models.TextChoices):
        EXITOSO = "exitoso", "Exitoso"
        REACCION = "reaccion", "Reacción adversa"
        PENDIENTE = "pendiente", "Pendiente"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="vaccine_records")
    animal = models.ForeignKey(Animal, on_delete=models.CASCADE, related_name="vaccine_records")
    vaccine_name = models.CharField(max_length=255)
    applied_at = models.DateTimeField()
    # Próxima dosis (el nombre de la columna es histórico: "vencimiento"). Tiene su
    # propio estado, independiente de `result` (que solo describe la dosis ya
    # aplicada, en `applied_at`): `next_dose_applied` dice si ya se dio.
    expires_at = models.DateField(help_text="Fecha de la próxima dosis")
    next_dose_applied = models.BooleanField(
        default=False, help_text="La próxima dosis (expires_at) ya se aplicó"
    )
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vaccine_records",
    )
    code = models.CharField(max_length=20, blank=True, default="")
    dose = models.DecimalField(max_digits=7, decimal_places=3, null=True, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    treatment_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo de la vacunación o tratamiento (COP)",
    )
    result = models.CharField(max_length=20, choices=Result.choices, default=Result.PENDIENTE)
    supply_used = models.ForeignKey(
        "inventory.Supply",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vaccine_records",
    )
    # Lo que se descontó de `supply_used` al crear el registro. Se fija al crear
    # y no cambia después: editar el registro no vuelve a mover el stock. Null en
    # registros sin insumo y en los creados antes de que existiera el campo.
    quantity_used = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Cantidad descontada del insumo al crear el registro",
    )
    # Descuento de la dosis: el insumo de categoría Vacuna que se llama como la
    # vacuna (`health.services.match_dose_supply`) y lo que se le descontó por la
    # dosis aplicada. Los fija el servidor al crear, nunca el cliente, y no cambian
    # después: son lo que el borrado devuelve. Null si no se descontó nada (ningún
    # insumo coincide, es el mismo `supply_used`, o no había stock) y en los
    # registros anteriores al campo, cuya dosis descontaba el navegador.
    dose_supply = models.ForeignKey(
        "inventory.Supply",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vaccine_dose_records",
        help_text="Insumo (categoría Vacuna) del que se descontó la dosis",
    )
    dose_quantity_used = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Cantidad descontada de dose_supply por la dosis al crear el registro",
    )

    objects = TenantManager()

    class Meta:
        db_table = "vaccine_records"
        ordering = ["-applied_at"]
        indexes = [
            models.Index(fields=["tenant", "-applied_at"], name="vaccrec_tenant_applied_idx"),
            # health/services.py filters expired / due-soon by date range.
            models.Index(fields=["tenant", "expires_at"], name="vaccrec_tenant_expires_idx"),
        ]

    def __str__(self):
        return f"{self.vaccine_name} — {self.animal}"

    # Dos fechas, dos estados independientes. `applied_at` / `result`: la dosis ya
    # aplicada (nunca futura). `expires_at` / `next_dose_applied`: la próxima dosis.
    # `result` NO decide si una próxima dosis está vencida o por vencer. Una próxima
    # dosis ya aplicada se ignora aunque su fecha haya pasado.
    @property
    def is_expired(self):
        """Vencida: la fecha de la próxima dosis ya pasó y no se aplicó."""
        return not self.next_dose_applied and self.expires_at < timezone.localdate()

    @property
    def is_due_soon(self):
        """Por vencer: la próxima dosis cae de hoy a 30 días y no se ha aplicado."""
        today = timezone.localdate()
        return not self.next_dose_applied and today <= self.expires_at <= today + timedelta(days=30)
