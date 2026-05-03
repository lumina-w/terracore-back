from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from core.audit import log_action
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsReadOnlyOrAbove
from .models import Animal
from .serializers import AnimalSerializer


class AnimalViewSet(viewsets.ModelViewSet):
    serializer_class = AnimalSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsReadOnlyOrAbove]
    queryset = Animal.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = Animal.objects.for_tenant(tenant)
        type_filter = self.request.query_params.get('type')
        health_filter = self.request.query_params.get('health_status')
        if type_filter:
            valid_types = Animal.Type.values
            if type_filter not in valid_types:
                raise ValidationError({'type': f'Valor inválido. Opciones: {valid_types}.'})
            qs = qs.filter(type=type_filter)
        if health_filter:
            valid_statuses = Animal.HealthStatus.values
            if health_filter not in valid_statuses:
                raise ValidationError({'health_status': f'Valor inválido. Opciones: {valid_statuses}.'})
            qs = qs.filter(health_status=health_filter)
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, 'CREATE', 'Animal', instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, 'DELETE', 'Animal', instance.pk)
        super().perform_destroy(instance)
