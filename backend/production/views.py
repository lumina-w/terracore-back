from datetime import datetime
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from core.audit import log_action
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from .models import ProductionBatch
from .serializers import ProductionBatchSerializer


class ProductionBatchViewSet(viewsets.ModelViewSet):
    serializer_class = ProductionBatchSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = ProductionBatch.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = ProductionBatch.objects.for_tenant(tenant)
        params = self.request.query_params
        if params.get('product_type'):
            valid_types = ProductionBatch.ProductType.values
            if params['product_type'] not in valid_types:
                raise ValidationError({'product_type': f'Valor inválido. Opciones: {valid_types}.'})
            qs = qs.filter(product_type=params['product_type'])
        for key in ('date__gte', 'date__lte'):
            if params.get(key):
                try:
                    datetime.strptime(params[key], '%Y-%m-%d')
                except ValueError:
                    raise ValidationError({'date': 'Formato inválido. Use YYYY-MM-DD.'})
        if params.get('date__gte'):
            qs = qs.filter(date__gte=params['date__gte'])
        if params.get('date__lte'):
            qs = qs.filter(date__lte=params['date__lte'])
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, 'CREATE', 'ProductionBatch', instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, 'DELETE', 'ProductionBatch', instance.pk)
        super().perform_destroy(instance)
