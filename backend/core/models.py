import uuid

from django.db import models
from django.db.models import F


class SyncFieldsMixin(models.Model):
    updated_at = models.DateTimeField(auto_now=True, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        skip_bump = kwargs.pop("_skip_version_bump", False)
        is_update = self.pk is not None and not self._state.adding
        if is_update and not skip_bump:
            type(self).objects.filter(pk=self.pk).update(version=F("version") + 1)
            self.refresh_from_db(fields=["version"])
        super().save(*args, **kwargs)


class Tenant(models.Model):
    class Plan(models.TextChoices):
        SEMILLA = "semilla", "Semilla"
        PROFESIONAL = "profesional", "Profesional"
        ENTERPRISE = "enterprise", "Enterprise"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.SEMILLA)
    active = models.BooleanField(default=True)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "tenants"

    def __str__(self):
        return self.name
