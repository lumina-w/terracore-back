import uuid
from datetime import timedelta
from decimal import Decimal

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
    """A health event of an animal: the shared history of Salud animal.

    The model keeps its historical name (and table) because vaccination was its
    only kind; `event_type` now says which event it is. Every type shares the
    animal, the date (`applied_at`), the facility and location the animal was in
    that day, who is responsible, who applied it and the notes. Each type uses its
    own fields on top: vaccination and treatment the product, dose and stock
    discount; review the findings; a health-status change the status before and
    after.
    """

    class EventType(models.TextChoices):
        VACUNACION = "vacunacion", "Vacunación"
        TRATAMIENTO = "tratamiento", "Tratamiento"
        REVISION = "revision", "Revisión"
        CAMBIO_ESTADO = "cambio_estado", "Cambio de estado de salud"

    class Result(models.TextChoices):
        EXITOSO = "exitoso", "Exitoso"
        REACCION = "reaccion", "Reacción adversa"
        PENDIENTE = "pendiente", "Pendiente"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="vaccine_records")
    animal = models.ForeignKey(Animal, on_delete=models.CASCADE, related_name="vaccine_records")
    event_type = models.CharField(
        max_length=20, choices=EventType.choices, default=EventType.VACUNACION
    )
    # Product of a vaccination or treatment (vaccine or medication name); empty on
    # a review or a status change.
    vaccine_name = models.CharField(max_length=255, blank=True, default="")
    applied_at = models.DateTimeField()
    # Where the animal was on `applied_at`, taken from its location history when
    # the event is saved and kept: a later move does not change it.
    facility = models.ForeignKey(
        "facilities.Facility",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="health_events",
    )
    location = models.CharField(max_length=255, blank=True, default="")
    # Team member who administered it; `responsible` is who answers for the event.
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="applied_health_events",
    )
    batch_lot = models.CharField(max_length=100, blank=True, default="")
    # Próxima dosis (el nombre de la columna es histórico: "vencimiento"). Tiene su
    # propio estado, independiente de `result` (que solo describe la dosis ya
    # aplicada, en `applied_at`): `next_dose_applied` dice si ya se dio.
    expires_at = models.DateField(null=True, blank=True, help_text="Fecha de la próxima dosis")
    # Hora de la próxima dosis, aparte de la fecha: vencida y por vencer siguen
    # comparando solo `expires_at`. Null en los registros anteriores y si no se dio.
    expires_time = models.TimeField(null=True, blank=True, help_text="Hora de la próxima dosis")
    next_dose_applied = models.BooleanField(
        default=False, help_text="La próxima dosis (expires_at) ya se aplicó"
    )
    # The application that gave this record's next dose, and its real date. Set
    # when the following vaccination of the same vaccine is registered for the
    # animal (`health.services.link_previous_dose`); both doses keep their row.
    next_dose_record = models.OneToOneField(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="previous_dose",
    )
    next_dose_applied_at = models.DateField(null=True, blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vaccine_records",
    )
    hours_worked = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    code = models.CharField(max_length=20, blank=True, default="")
    dose = models.DecimalField(max_digits=7, decimal_places=3, null=True, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    treatment_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo extra del evento: mano de obra u otros gastos (COP)",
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

    # Stock the product itself used: the dose converted to the supply's unit
    # (`inventory.units.dose_to_stock`), with the unit and unit cost of that day
    # and the stock movement it left. Set once on create, like `quantity_used`.
    dose_supply = models.ForeignKey(
        "inventory.Supply",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dose_health_events",
    )
    dose_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    dose_supply_unit = models.CharField(max_length=50, blank=True, default="")
    dose_unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    dose_movement = models.ForeignKey(
        "inventory.StockMovement",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    findings = models.TextField(blank=True, default="")
    health_status_before = models.CharField(
        max_length=20, choices=Animal.HealthStatus.choices, blank=True, default=""
    )
    health_status_after = models.CharField(
        max_length=20, choices=Animal.HealthStatus.choices, blank=True, default=""
    )

    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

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
        return f"{self.vaccine_name or self.get_event_type_display()} - {self.animal}"

    @property
    def product_cost(self):
        """Cost of the product consumed: the stock it used at that day's unit cost."""
        if self.dose_quantity is None or self.dose_unit_cost is None:
            return None
        return (self.dose_quantity * self.dose_unit_cost).quantize(Decimal("0.01"))

    @property
    def total_cost(self):
        """Extra cost (`treatment_cost`: labour, transport) plus the product consumed."""
        extra = self.treatment_cost or Decimal("0")
        return extra + (self.product_cost or Decimal("0"))

    # Dos fechas, dos estados independientes. `applied_at` / `result`: la dosis ya
    # aplicada (nunca futura). `expires_at` / `next_dose_applied`: la próxima dosis.
    # `result` NO decide si una próxima dosis está vencida o por vencer. Una próxima
    # dosis ya aplicada se ignora aunque su fecha haya pasado.
    @property
    def animal_in_herd(self):
        """El animal sigue en el hato: no borrado, no dado de baja y no fallecido.

        La próxima dosis de un animal que ya salió nunca se va a aplicar, así que
        no vence ni está por vencer. Misma regla que `Animal.in_herd_q`, más el
        borrado suave (`in_herd_q` de este modelo es su versión en consultas).
        """
        animal = self.animal
        return (
            animal.deleted_at is None
            and animal.exit_reason is None
            and animal.health_status != Animal.HealthStatus.FALLECIDO
        )

    @property
    def is_expired(self):
        """Vencida: la fecha de la próxima dosis ya pasó y no se aplicó."""
        return (
            self.expires_at is not None
            and not self.next_dose_applied
            and self.expires_at < timezone.localdate()
            and self.animal_in_herd
        )

    @property
    def is_due_soon(self):
        """Por vencer: la próxima dosis cae de hoy a 30 días y no se ha aplicado."""
        today = timezone.localdate()
        return (
            self.expires_at is not None
            and not self.next_dose_applied
            and today <= self.expires_at <= today + timedelta(days=30)
            and self.animal_in_herd
        )

    @staticmethod
    def in_herd_q():
        """Filtro de `animal_in_herd`: vacunas de animales que siguen en el hato."""
        return models.Q(animal__deleted_at__isnull=True) & Animal.in_herd_q("animal__")
