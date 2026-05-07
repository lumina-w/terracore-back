from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from rest_framework import viewsets
from django.db import IntegrityError
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import ProductionBatch
from .serializers import ProductionBatchSerializer
from .services import get_filtered_batches


@extend_schema_view(
    list=extend_schema(
        tags=["Production"],
        parameters=[
            OpenApiParameter("product_type", OpenApiTypes.STR, required=False,
                enum=["leche", "carne", "huevo", "miel", "lana", "otro"]),
            OpenApiParameter("date__gte", OpenApiTypes.DATE, required=False,
                description="Batches on or after this date (YYYY-MM-DD)."),
            OpenApiParameter("date__lte", OpenApiTypes.DATE, required=False,
                description="Batches on or before this date (YYYY-MM-DD)."),
        ],
    ),
    create=extend_schema(tags=["Production"]),
    retrieve=extend_schema(tags=["Production"]),
    update=extend_schema(tags=["Production"]),
    partial_update=extend_schema(tags=["Production"]),
    destroy=extend_schema(tags=["Production"]),
)
class ProductionBatchViewSet(viewsets.ModelViewSet):
    serializer_class = ProductionBatchSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = ProductionBatch.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_batches(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"batch_code": "Ya existe un lote con este código."}
            )
        log_action(self.request.user, "CREATE", "ProductionBatch", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "ProductionBatch", instance.pk)
        super().perform_destroy(instance)
