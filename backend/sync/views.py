import logging
from datetime import UTC, datetime

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

from .serializers import (
    AnimalSyncSerializer,
    ProductionBatchSyncSerializer,
    SupplySyncSerializer,
    ToolSyncSerializer,
    VaccineRecordSyncSerializer,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = 500

_MODELS = [
    ("animals", Animal, AnimalSyncSerializer),
    ("supplies", Supply, SupplySyncSerializer),
    ("tools", Tool, ToolSyncSerializer),
    ("production_batches", ProductionBatch, ProductionBatchSyncSerializer),
    ("vaccine_records", VaccineRecord, VaccineRecordSyncSerializer),
]


def _parse_last_sync(raw):
    if not raw:
        return None
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
    ):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


@extend_schema(tags=["Sync"])
class SyncView(APIView):
    permission_classes = [IsAuthenticated]

    def _tenant(self, request):
        """Sin esto, filtrar por tenant=None degrada a tenant__isnull=True en
        vez de cortar, que es lo que hace el resto de las vistas."""
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get(self, request):
        tenant = self._tenant(request)
        last_sync = _parse_last_sync(request.query_params.get("last_sync"))

        payload = {"server_timestamp": timezone.now().isoformat()}

        for key, Model, Serializer in _MODELS:
            qs = Model.objects.filter(tenant=tenant)
            if last_sync:
                qs = qs.filter(updated_at__gt=last_sync)
            qs = qs.order_by("updated_at")

            has_more = qs.count() > PAGE_SIZE
            page = qs[:PAGE_SIZE]

            payload[key] = Serializer(page, many=True).data
            if has_more:
                payload[f"{key}_has_more"] = True

        return Response(payload)

    def post(self, request):
        tenant = self._tenant(request)
        server_timestamp = timezone.now().isoformat()
        accepted = []
        conflicts = []

        for key, Model, Serializer in _MODELS:
            records = request.data.get(key, [])
            if not isinstance(records, list):
                continue

            for record in records:
                record_id = record.get("id")
                if not record_id:
                    continue

                client_version = record.get("version", 1)
                client_deleted_at = record.get("deleted_at")

                try:
                    instance = Model.objects.get(pk=record_id, tenant=tenant)
                except Model.DoesNotExist:
                    try:
                        serializer = Serializer(data=record)
                        if serializer.is_valid():
                            obj = serializer.save(tenant=tenant)
                            accepted.append(str(obj.pk))
                        else:
                            logger.warning(
                                "Sync create validation failed for %s %s: %s",
                                key,
                                record_id,
                                serializer.errors,
                            )
                    except Exception:
                        logger.exception("Sync create error for %s %s", key, record_id)
                    continue

                server_version = instance.version

                if client_version >= server_version:
                    try:
                        if client_deleted_at:
                            instance.soft_delete()
                        else:
                            serializer = Serializer(instance, data=record, partial=True)
                            if serializer.is_valid():
                                obj = serializer.save()
                                obj.version = server_version + 1
                                obj.save(update_fields=["version"])
                            else:
                                logger.warning(
                                    "Sync update validation failed for %s %s: %s",
                                    key,
                                    record_id,
                                    serializer.errors,
                                )
                                continue
                        accepted.append(str(instance.pk))
                    except Exception:
                        logger.exception("Sync update error for %s %s", key, record_id)
                else:
                    conflicts.append(Serializer(instance).data)

        return Response(
            {
                "server_timestamp": server_timestamp,
                "conflicts": conflicts,
                "accepted": accepted,
            }
        )
