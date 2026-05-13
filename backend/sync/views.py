from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .serializers import SyncRequestSerializer, SyncResponseSerializer


class SyncView(APIView):
    """POST /api/v1/sync/ — endpoint bidireccional de sincronización offline-first."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Sync"],
        request=SyncRequestSerializer,
        responses={200: SyncResponseSerializer},
    )
    def post(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        request_serializer = SyncRequestSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)
        data = request_serializer.validated_data

        result = services.sync(
            tenant=tenant,
            user=request.user,
            last_sync_at=data.get("last_sync_at"),
            changes=data.get("changes", []),
        )

        response_serializer = SyncResponseSerializer(result)
        return Response(response_serializer.data)
