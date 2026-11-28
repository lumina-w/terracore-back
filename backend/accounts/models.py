import secrets
import uuid
from datetime import timedelta

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone

from core.models import Tenant


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        """Todo el correo en minúsculas, no solo el dominio.

        Django normaliza únicamente el dominio. Con la parte local tal como se
        tecleó, registro, confirmación, reenvío, login, recuperación y Google
        resolvían la misma persona de formas distintas (y `Ana@x.com` nunca
        podía confirmar). Las cuentas anteriores conservan lo que tenían: se
        encuentran con `by_email`, que no distingue mayúsculas.
        """
        return super().normalize_email((email or "").strip()).lower()

    def by_email(self, email):
        """Usuarios cuyo correo coincide sin distinguir mayúsculas (queryset)."""
        return self.filter(email__iexact=(email or "").strip())

    def get_by_natural_key(self, username):
        """Lo que usa el login. Prefiere la coincidencia exacta y, si no hay,
        la que solo difiere en mayúsculas (cuentas anteriores a la
        normalización)."""
        username = (username or "").strip()
        try:
            return self.get(email=username)
        except self.model.DoesNotExist:
            matches = list(self.by_email(username)[:2])
            if len(matches) == 1:
                return matches[0]
            raise

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        OPERATOR = "operator", "Operator"
        READONLY = "readonly", "Solo lectura"

    class DocumentType(models.TextChoices):
        CC = "CC", "Cédula de ciudadanía"
        CE = "CE", "Cédula de extranjería"
        PA = "PA", "Pasaporte"
        PPT = "PPT", "Permiso por Protección Temporal"
        PEP = "PEP", "Permiso Especial de Permanencia"
        DIE = "DIE", "Documento de identificación extranjero"

    class TrialStatus(models.TextChoices):
        ACTIVE = "active", "Activo"
        EXPIRED = "expired", "Expirado"

    class SubscriptionStatus(models.TextChoices):
        ACTIVE = "active", "Activo"
        INACTIVE = "inactive", "Inactivo"
        CANCELLED = "cancelled", "Cancelado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="users", null=True, blank=True
    )
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255, default="")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.READONLY)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    phone = models.CharField(max_length=50, blank=True, default="")
    position = models.CharField(max_length=100, blank=True, default="")
    documento_tipo = models.CharField(
        max_length=3, choices=DocumentType.choices, blank=True, default=""
    )
    documento = models.CharField(max_length=50, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    date_joined = models.DateTimeField(default=timezone.now)
    code = models.CharField(max_length=20, blank=True, default="")
    trial_start_date = models.DateTimeField(null=True, blank=True)
    trial_end_date = models.DateTimeField(null=True, blank=True)
    trial_status = models.CharField(
        max_length=10, choices=TrialStatus.choices, default=TrialStatus.ACTIVE
    )
    subscription_status = models.CharField(
        max_length=20, choices=SubscriptionStatus.choices, default=SubscriptionStatus.ACTIVE
    )
    must_change_password = models.BooleanField(default=False)
    # Se enciende con el primer `UserFacilityPermission` del usuario y no se apaga
    # al quitarle accesos: sin él, retirar la última sede dejaba al usuario sin
    # filas y, por tanto, sin restricción (veía todo el tenant). Encendido y sin
    # filas, el usuario no ve ninguna sede (`facilities.services.permitted_facility_ids`).
    facility_access_restricted = models.BooleanField(default=False)
    # Sube en uno cada vez que cambia la contraseña (`accounts.services.set_new_password`).
    # Cada JWT lleva en el claim `session_version` el valor que había al emitirlo y
    # solo sirve mientras coincida, así que un access o un refresh anterior al cambio
    # deja de valer en el acto (`accounts.services.session_is_current`).
    session_version = models.PositiveIntegerField(default=0)
    # Constancia de que la persona aceptó los textos legales: cuándo (hora del
    # servidor) y qué versión de cada documento que nombra la casilla
    # (`accounts.constants`). Sin valor en las cuentas anteriores y en un usuario
    # invitado, hasta que acepta al entrar (`accounts.services.record_terms_acceptance`).
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    terms_versions = models.JSONField(default=dict, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        db_table = "users"

    @property
    def is_trial_expired(self) -> bool:
        if self.trial_end_date is None:
            return False
        return timezone.now() > self.trial_end_date

    def save(self, *args, **kwargs):
        if not self.code and self.tenant_id:
            count = User.objects.filter(tenant_id=self.tenant_id).count() + 1
            self.code = f"USR-{count:03d}"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email


class PasswordResetToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="password_reset_tokens")
    token = models.CharField(max_length=64, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)
    # Vencimiento propio. Sin valor rige la hora de siempre desde `created_at`;
    # la invitación de un usuario nuevo lo fija a varios días, porque quien la
    # recibe no siempre abre el correo en la hora siguiente.
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "used_at"])]

    def __str__(self):
        return f"PasswordResetToken({self.user.email}, {self.created_at:%Y-%m-%d})"

    def is_valid(self) -> bool:
        from datetime import timedelta

        if self.used_at is not None:
            return False
        if self.expires_at is not None:
            return timezone.now() <= self.expires_at
        return (timezone.now() - self.created_at) <= timedelta(hours=1)


class LoginLocation(models.Model):
    """Posición aproximada que una persona autorizó al iniciar sesión."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="login_locations")
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="login_locations")
    latitude = models.DecimalField(max_digits=4, decimal_places=2)
    longitude = models.DecimalField(max_digits=5, decimal_places=2)
    accuracy_meters = models.PositiveIntegerField(null=True, blank=True)
    consented_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["tenant", "-created_at"])]

    def __str__(self):
        return f"LoginLocation({self.user.email}, {self.created_at:%Y-%m-%d %H:%M})"


class EmailConfirmationToken(models.Model):
    # El código es corto porque el usuario lo teclea. Lo que impide fuerza
    # bruta no es su longitud, sino que la confirmación exige también el email
    # (hay que apuntar a una cuenta concreta) y que MAX_ATTEMPTS quema el token
    # tras unos pocos fallos.
    MAX_ATTEMPTS = 5

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="email_confirmation_token"
    )
    code = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "email_confirmation_tokens"

    def __str__(self):
        return f"EmailConfirmationToken({self.user.email})"

    def is_valid(self):
        return self.expires_at > timezone.now() and self.attempts < self.MAX_ATTEMPTS

    def register_failed_attempt(self):
        self.attempts += 1
        self.save(update_fields=["attempts"])

    @classmethod
    def create_for_user(cls, user):
        cls.objects.filter(user=user).delete()
        code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = timezone.now() + timedelta(minutes=15)
        return cls.objects.create(user=user, code=code, expires_at=expires_at)


def _private_storage():
    import os

    from django.conf import settings
    from django.core.files.storage import FileSystemStorage

    class PrivateStorage(FileSystemStorage):
        """Files under `PRIVATE_MEDIA_ROOT`, read when used (not at import) and with no url.

        Never under MEDIA_ROOT: nginx serves /media/ to anyone, and these are identity
        documents. Nothing serves this directory; staff read a file through the console.
        """

        @property
        def base_location(self):
            return settings.PRIVATE_MEDIA_ROOT

        @property
        def location(self):
            return os.path.abspath(self.base_location)

        def url(self, name):
            raise ValueError("Private files have no public url.")

    return PrivateStorage()


def _verification_path(instance, filename):
    return f"verifications/{instance.tenant_id}/{filename}"


class VerificationRequest(models.Model):
    """Documents an admin uploads so staff can confirm their identity and the NIT by hand.

    Optional. The files only live while the request is pending: reviewing it, either
    way, deletes them and keeps the result (who reviewed, when, and why if refused).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        APPROVED = "approved", "Aprobada"
        REJECTED = "rejected", "Rechazada"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="verifications")
    submitted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    # What the documents are checked against, as it was when they were sent.
    full_name = models.CharField(max_length=255)
    documento_tipo = models.CharField(max_length=3)
    documento = models.CharField(max_length=50)
    nit = models.CharField(max_length=30, blank=True, default="")
    id_front = models.FileField(
        storage=_private_storage, upload_to=_verification_path, blank=True, max_length=255
    )
    id_back = models.FileField(
        storage=_private_storage, upload_to=_verification_path, blank=True, max_length=255
    )
    rut = models.FileField(
        storage=_private_storage, upload_to=_verification_path, blank=True, max_length=255
    )
    includes_company = models.BooleanField(default=False)
    consent_at = models.DateTimeField()
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    rejection_reason = models.TextField(blank=True, default="")

    class Meta:
        db_table = "verification_requests"
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(status="pending"),
                name="one_pending_verification_per_tenant",
            )
        ]

    def __str__(self):
        return f"{self.full_name} ({self.get_status_display()})"
