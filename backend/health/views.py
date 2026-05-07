from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from django.db import IntegrityError
from rest_framework import viewsets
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
        super().perform_destroy(instance)
