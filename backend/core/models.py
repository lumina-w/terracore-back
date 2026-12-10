import uuid
from datetime import timedelta

from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

# Días de la prueba gratuita. Corre desde el registro, con o sin tarjeta: es lo
# que promete la landing, "14 días sin tarjeta". Vive aquí y no en `billing`
# porque `Tenant.save` la necesita para no dejar nunca una prueba sin fecha.
TRIAL_DAYS = 14


class Tenant(models.Model):
    class Plan(models.TextChoices):
        SEMILLA = "semilla", "Semilla"
        PROFESIONAL = "profesional", "Profesional"
        ENTERPRISE = "enterprise", "Enterprise"

    class OperationType(models.TextChoices):
        GANADERA = "ganadera", "Ganadera"
        AGRICOLA = "agricola", "Agrícola"
        MIXTA = "mixta", "Mixta"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    nit = models.CharField(max_length=50, null=True, blank=True, unique=True, default=None)
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.SEMILLA)
    operation_type = models.CharField(
        max_length=20,
        choices=OperationType.choices,
        default=OperationType.MIXTA,
        help_text=(
            "Qué produce el cliente. Decide qué módulos ve: una operación "
            "ganadera no muestra Cultivos y una agrícola no muestra Animales. "
            "El default es mixta, que muestra ambos."
        ),
    )
    active = models.BooleanField(default=True)
    name_is_provisional = models.BooleanField(
        default=False,
        help_text=(
            "True mientras `name` es el nombre provisional de una cuenta creada con "
            "Google, que el usuario no escribió. Se apaga al guardar un nombre real."
        ),
    )
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    erased_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Cuándo se borraron los datos del cliente. La fila queda, sin datos personales, "
            "solo para que sus pagos sigan atados a un id opaco (IPI-DATA-08)."
        ),
    )
    custom_price_cents = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Precio acordado por periodo, en centavos de COP, para un plan con precio a la "
            "medida (Enterprise). Vacío: se cobra el precio de lista del plan."
        ),
    )
    next_billing_date = models.DateField(null=True, blank=True)
    billing_status = models.CharField(
        max_length=20,
        choices=[
            ("trial", "Trial"),
            ("active", "Activo"),
            ("past_due", "Vencido"),
            ("cancelled", "Cancelado"),
        ],
        default="trial",
    )
    # null=True vs. an empty-string default is a schema/data decision, not a lint
    # fix — changing it needs a migration and a call on existing NULL rows.
    referral_code = models.CharField(  # noqa: DJ001
        max_length=50,
        null=True,
        blank=True,
        db_index=True,
        help_text="Código del referidor que trajo este cliente",
    )
    cancellation_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Momento en que el cliente pidió cancelar. Null si no hay cancelación pendiente.",
    )
    cancellation_effective_at = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Fecha en que la cancelación surte efecto. Hasta entonces el servicio "
            "sigue activo y no se cobra."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # Bumped by every save and by `commercial` when a billing field changes
    # through `save(update_fields=...)`; Lúmina OS pages accounts by it.
    updated_at = models.DateTimeField(auto_now=True, db_index=True, db_default=Now())

    class Meta:
        db_table = "tenants"
        constraints = [
            # Sin fecha, la prueba no vence: `TrialExpiredMiddleware` nunca pasa
            # la cuenta a solo lectura y `/billing/status/` no puede contar los
            # días. El `save` la completa; esto ataja lo que lo salta
            # (`QuerySet.update`, SQL a mano).
            models.CheckConstraint(
                condition=~models.Q(billing_status="trial") | models.Q(trial_ends_at__isnull=False),
                name="tenant_trial_has_end_date",
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Toda prueba tiene fecha de fin. Un alta que no pasa por `start_trial`
        # (el admin, un script, los tests) arranca la suya al guardarse.
        if self.billing_status == "trial" and self.trial_ends_at is None:
            self.trial_ends_at = timezone.now() + timedelta(days=TRIAL_DAYS)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "trial_ends_at" not in update_fields:
                kwargs["update_fields"] = [*update_fields, "trial_ends_at"]
        super().save(*args, **kwargs)

    @property
    def has_scheduled_cancellation(self) -> bool:
        return self.cancellation_effective_at is not None


class ReferralCode(models.Model):
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(
        max_length=100,
        help_text="Persona o canal al que pertenece este código (ej: Dani Pérez, Instagram Bio)",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "referral_codes"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="companies")
    owner = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="companies")
    nit = models.CharField(max_length=30, blank=True, default="")
    nombre_legal = models.CharField(max_length=255)
    direction = models.CharField(max_length=255, blank=True, default="")
    codigo_licencia = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "companies"
        unique_together = ("nit", "tenant")

    def __str__(self):
        return self.nombre_legal


class AuditEventQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError("Audit events are append-only.")

    def delete(self):
        raise PermissionError("Audit events are append-only.")


class AuditEvent(models.Model):
    """Append-only trail of sensitive actions. No API writes or deletes these rows."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # SET_NULL keeps the trail when a tenant or user is removed.
    tenant = models.ForeignKey(
        Tenant, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    user = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    user_email = models.CharField(max_length=254, blank=True, default="")
    action = models.CharField(max_length=40)
    model_name = models.CharField(max_length=80, blank=True, default="")
    object_id = models.CharField(max_length=64, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        db_table = "audit_events"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "-created_at"])]

    def __str__(self):
        return f"{self.action} {self.model_name} {self.object_id}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionError("Audit events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Audit events are append-only.")
