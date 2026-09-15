import uuid

from django.db import models

from accounts.models import User
from core.models import Tenant


class ExportRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        APPROVED = "approved", "Aprobada"
        REJECTED = "rejected", "Rechazada"
        CONSUMED = "consumed", "Consumida"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="export_requests")
    requested_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="export_requests")
    module = models.CharField(max_length=50)
    row_count = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "export_requests"
        ordering = ["-created_at"]

    def __str__(self):
        return f"ExportRequest({self.module}, {self.status})"
