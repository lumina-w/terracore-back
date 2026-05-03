from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsReadOnlyOrAbove
from .models import ProductionBatch
from .serializers import ProductionBatchSerializer


class ProductionBatchViewSet(viewsets.ModelViewSet):
    serializer_class = ProductionBatchSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsReadOnlyOrAbove]
    queryset = ProductionBatch.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = ProductionBatch.objects.for_tenant(tenant)
        params = self.request.query_params
        if params.get('product_type'):
            qs = qs.filter(product_type=params['product_type'])
        if params.get('date__gte'):
            qs = qs.filter(date__gte=params['date__gte'])
        if params.get('date__lte'):
            qs = qs.filter(date__lte=params['date__lte'])
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        serializer.save(tenant=tenant)
