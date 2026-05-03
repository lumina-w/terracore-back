from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from .services import get_dashboard_metrics


class DashboardView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]

    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        return Response(get_dashboard_metrics(tenant))
