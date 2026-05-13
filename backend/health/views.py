from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import VaccineRecord
from .serializers import VaccineRecordSerializer
from .services import get_filtered_vaccine_records


@extend_schema_view(
    list=extend_schema(
        tags=["Health"],
        parameters=[
            OpenApiParameter("expired", OpenApiTypes.STR, required=False,
                enum=["true"], description="Return only expired vaccine records."),
            OpenApiParameter("due_soon", OpenApiTypes.STR, required=False,
                enum=["true"], description="Return records expiring within 30 days."),
            OpenApiParameter("animal_id", OpenApiTypes.UUID, required=False,
                description="Filter by animal UUID."),
        ],
    ),
    create=extend_schema(tags=["Health"]),
    retrieve=extend_schema(tags=["Health"]),
    update=extend_schema(tags=["Health"]),
    partial_update=extend_schema(tags=["Health"]),
    destroy=extend_schema(tags=["Health"]),
)
class VaccineRecordViewSet(viewsets.ModelViewSet):
    serializer_class = VaccineRecordSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = VaccineRecord.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_vaccine_records(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError({"code": "Ya existe un registro con este código."})
        log_action(self.request.user, "CREATE", "VaccineRecord", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "VaccineRecord", instance.pk)
        instance.deleted_at = timezone.now()
        instance.save()

    @action(detail=False, methods=['post'], url_path='import')
    def bulk_import(self, request):
        records = request.data.get('records', [])
        if not isinstance(records, list) or not records:
            return Response({'detail': 'Se requiere una lista de registros.'}, status=400)

        created = 0
        errors  = []

        with transaction.atomic():
            savepoint = transaction.savepoint()
            for i, record in enumerate(records):
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        serializer.save(tenant=request.tenant)
                        created += 1
                    except Exception as e:
                        errors.append({'row': i + 1, 'detail': str(e)})
                else:
                    first_error = next(iter(serializer.errors.values()), ['Error'])[0]
                    errors.append({'row': i + 1, 'detail': str(first_error)})

            if errors and created == 0:
                transaction.savepoint_rollback(savepoint)
            else:
                transaction.savepoint_commit(savepoint)

        return Response({
            'created': created,
            'errors':  errors,
            'total':   len(records),
        }, status=201 if created > 0 else 400)
