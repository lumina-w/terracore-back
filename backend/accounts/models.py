import random
import uuid
from datetime import timedelta

from core.models import Tenant
from django.contrib.auth.models import (
    AbstractBaseUser, BaseUserManager, PermissionsMixin,
)
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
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

    class TrialStatus(models.TextChoices):
        ACTIVE  = 'active',  'Activo'
        EXPIRED = 'expired', 'Expirado'

    class Plan(models.TextChoices):
        TRIAL       = 'trial',       'Trial'
        SEMILLA     = 'semilla',     'Semilla'
        PROFESIONAL = 'profesional', 'Profesional'
        ENTERPRISE  = 'enterprise',  'Enterprise'

    class SubscriptionStatus(models.TextChoices):
        ACTIVE    = 'active',    'Activo'
        INACTIVE  = 'inactive',  'Inactivo'
        CANCELLED = 'cancelled', 'Cancelado'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="users", null=True, blank=True
    )
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255, default="")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.READONLY)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    phone = models.CharField(max_length=50, blank=True, default='')
    cargo     = models.CharField(max_length=100, blank=True, default='')
    documento = models.CharField(max_length=50,  blank=True, default='')
    direccion = models.CharField(max_length=255, blank=True, default='')
    avatar = models.ImageField(upload_to='avatars/', null=True, blank=True)
    date_joined = models.DateTimeField(default=timezone.now)
    code = models.CharField(max_length=20, blank=True, default='')
    job_title = models.CharField(max_length=255, blank=True, default='')
    trial_start_date    = models.DateTimeField(null=True, blank=True)
    trial_end_date      = models.DateTimeField(null=True, blank=True)
    trial_status        = models.CharField(max_length=10, choices=TrialStatus.choices, default=TrialStatus.ACTIVE)
    plan                = models.CharField(max_length=20, choices=Plan.choices, default=Plan.TRIAL)
    subscription_status = models.CharField(max_length=20, choices=SubscriptionStatus.choices, default=SubscriptionStatus.ACTIVE)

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

    class Meta:
        indexes = [models.Index(fields=["user", "used_at"])]

    def is_valid(self) -> bool:
        from datetime import timedelta
        return self.used_at is None and (timezone.now() - self.created_at) <= timedelta(hours=1)


class InvitationToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="invitation_tokens")
    token = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=["user", "token"])]


class EmailConfirmationToken(models.Model):
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="email_confirmation_token"
    )
    code = models.CharField(max_length=6, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "email_confirmation_tokens"

    def is_valid(self):
        return self.expires_at > timezone.now()

    @classmethod
    def create_for_user(cls, user):
        cls.objects.filter(user=user).delete()
        code = f"{random.randint(0, 999999):06d}"
        expires_at = timezone.now() + timedelta(minutes=15)
        return cls.objects.create(user=user, code=code, expires_at=expires_at)
