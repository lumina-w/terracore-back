import calendar
import uuid
from datetime import date

from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


def _add_calendar_months(base: date, months: int) -> date:
    year = base.year + (base.month - 1 + months) // 12
    month = (base.month - 1 + months) % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def format_animal_age(birth_date, today=None) -> str:
    """Format an animal's age as 'X años, Y meses, Z semanas, W días'."""
    if not birth_date:
        return ""
    if isinstance(birth_date, str):
        birth_date = date.fromisoformat(birth_date[:10])
    ref = today or timezone.localdate()
    if ref <= birth_date:
        return "0 días"

    total_months = (ref.year - birth_date.year) * 12 + (ref.month - birth_date.month)
    anchor = _add_calendar_months(birth_date, total_months)
    if anchor > ref:
        total_months -= 1
        anchor = _add_calendar_months(birth_date, total_months)

    years, months = divmod(total_months, 12)
    rem_days = (ref - anchor).days
    weeks, days = divmod(rem_days, 7)

    parts = []
    if years:
        parts.append(f"{years} {'año' if years == 1 else 'años'}")
    if months:
        parts.append(f"{months} {'mes' if months == 1 else 'meses'}")
    if weeks:
        parts.append(f"{weeks} {'semana' if weeks == 1 else 'semanas'}")
    if days:
        parts.append(f"{days} {'día' if days == 1 else 'días'}")
    return ", ".join(parts) if parts else "0 días"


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
        # Slaughter: the animal leaves the herd and its meat becomes a production batch.
        BENEFICIO = "beneficio", "Beneficio"
        OTRO = "otro", "Otro"

    class Purpose(models.TextChoices):
        LECHE = "leche", "Leche"
        HUEVOS_CONSUMO = "huevos_consumo", "Huevos para consumo"
        HUEVOS_FERTILES = "huevos_fertiles", "Huevos fértiles"
        REPRODUCCION = "reproduccion", "Reproducción"
        CARNE = "carne", "Carne"
        FIBRA = "fibra", "Fibra"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="animals")
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices)
    breed = models.CharField(max_length=100)
    # Obligatorio al crear (serializer); vacío en la base para los animales anteriores.
    sex = models.CharField(max_length=10, choices=Sex.choices, blank=True, default="")
    # Species inside the type where it matters (aves: gallina, codorniz, pato...).
    species = models.CharField(max_length=50, blank=True, default="")
    # Productive purposes, several per animal (`Purpose` values). Empty means not
    # marked: a production batch does not exclude it.
    purposes = models.JSONField(default=list, blank=True)
    # The mother, when the animal was born in the herd (birth record).
    mother = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="offspring"
    )
    birth_date = models.DateField()
    age = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Edad del animal en años, meses, semanas y días",
    )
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
        ordering = ["-created_at"]
        constraints = [
            # Solo los animales vigentes reservan su código: el de uno borrado
            # (borrado suave, `deleted_at`) se puede volver a usar, para cargar
            # bien un animal que se eliminó por haberlo cargado mal.
            models.UniqueConstraint(
                fields=["tenant", "code"],
                condition=models.Q(deleted_at__isnull=True),
                name="animal_tenant_code_live_uniq",
            ),
        ]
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
        if self.birth_date:
            self.age = format_animal_age(self.birth_date)
        previous = None
        if not self._state.adding:
            previous = Animal.objects.filter(pk=self.pk).values("facility_id", "location").first()
        super().save(*args, **kwargs)
        self._record_location(previous)

    @classmethod
    def in_herd_q(cls, prefix=""):
        """Filter animals that have not left the herd and are not deceased."""
        return Q(**{f"{prefix}exited_at__isnull": True}) & ~Q(
            **{f"{prefix}health_status": cls.HealthStatus.FALLECIDO}
        )

    def _record_location(self, previous):
        """Keep `AnimalLocation` in step: one entry when the animal is created and
        one each time its facility or location changes (grazing rotation).

        A new animal is there since it entered the herd (`acquired_at`); a move
        counts from today, the day it is saved.
        """
        if previous is not None and (
            previous["facility_id"] == self.facility_id and previous["location"] == self.location
        ):
            return
        if previous is None:
            since = self.acquired_at or self.birth_date or timezone.localdate()
        else:
            since = timezone.localdate()
        if isinstance(since, str):
            since = date.fromisoformat(since)
        AnimalLocation.objects.update_or_create(
            animal=self,
            since=since,
            defaults={
                "tenant_id": self.tenant_id,
                "facility_id": self.facility_id,
                "location": self.location or "",
            },
        )

    def location_on(self, day):
        """Facility and location the animal was in on `day`, from its history.

        Before the first entry it answers with that first one: the herd has no
        record of where it was earlier, and it is the closest known place.
        """
        history = self.location_history.all()
        entry = history.filter(since__lte=day).order_by("-since", "-created_at").first()
        if entry is None:
            entry = history.order_by("since", "created_at").first()
        if entry is None:
            return self.facility_id, self.location or ""
        return entry.facility_id, entry.location


class AnimalLocation(models.Model):
    """Where an animal was from `since` on: its facility and its location
    (potrero, corral). The next entry by date closes it. Health events read it to
    store where the animal was on the day of the event, so a later move (a
    pasture rotation) does not rewrite that history."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="animal_locations")
    animal = models.ForeignKey(Animal, on_delete=models.CASCADE, related_name="location_history")
    facility = models.ForeignKey(
        Facility, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    location = models.CharField(max_length=255, blank=True, default="")
    since = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "animal_locations"
        ordering = ["animal", "-since"]
        constraints = [
            models.UniqueConstraint(fields=["animal", "since"], name="animal_location_day_uniq"),
        ]

    def __str__(self):
        return f"{self.animal_id} @ {self.location} since {self.since}"
