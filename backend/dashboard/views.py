from datetime import timedelta
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly

from animals.models import Animal
from inventory.models import Supply
from health.models import VaccineRecord
from production.models import ProductionBatch


class DashboardView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]

    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')

        today = timezone.localdate()
        first_this_month = today.replace(day=1)
        last_month_end = first_this_month - timedelta(days=1)
        first_last_month = last_month_end.replace(day=1)

        animals_active = (
            Animal.objects.filter(tenant=tenant)
            .exclude(health_status=Animal.HealthStatus.FALLECIDO)
            .count()
        )

        animals_this_month = Animal.objects.filter(
            tenant=tenant,
            created_at__date__gte=first_this_month,
        ).count()

        supplies_low_stock = Supply.objects.filter(
            tenant=tenant,
            quantity__lt=F('min_quantity'),
        ).count()

        vaccines_expired = VaccineRecord.objects.filter(
            tenant=tenant,
            expires_at__lt=today,
        ).count()

        vaccines_due_soon = VaccineRecord.objects.filter(
            tenant=tenant,
            expires_at__gte=today,
            expires_at__lte=today + timedelta(days=30),
        ).count()

        def _production_by_type(date_gte, date_lte):
            rows = (
                ProductionBatch.objects
                .filter(tenant=tenant, date__gte=date_gte, date__lte=date_lte)
                .values('product_type')
                .annotate(total=Sum('quantity'))
            )
            return {row['product_type']: float(row['total']) for row in rows}

        return Response({
            'animals_active': animals_active,
            'animals_this_month': animals_this_month,
            'supplies_low_stock': supplies_low_stock,
            'vaccines_expired': vaccines_expired,
            'vaccines_due_soon': vaccines_due_soon,
            'production_this_month': _production_by_type(first_this_month, today),
            'production_last_month': _production_by_type(first_last_month, last_month_end),
        })
