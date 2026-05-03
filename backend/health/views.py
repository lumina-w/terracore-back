from datetime import timedelta
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsReadOnlyOrAbove
from .models import VaccineRecord
from .serializers import VaccineRecordSerializer


class VaccineRecordViewSet(viewsets.ModelViewSet):
    serializer_class = VaccineRecordSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsReadOnlyOrAbove]
    queryset = VaccineRecord.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = VaccineRecord.objects.for_tenant(tenant)
        params = self.request.query_params
        today = timezone.localdate()
        if params.get('expired') == 'true':
            qs = qs.filter(expires_at__lt=today)
        if params.get('due_soon') == 'true':
            qs = qs.filter(expires_at__gte=today, expires_at__lte=today + timedelta(days=30))
        if params.get('animal_id'):
            qs = qs.filter(animal_id=params['animal_id'])
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        serializer.save(tenant=tenant)
