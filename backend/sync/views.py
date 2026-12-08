from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sync.services import apply_push, build_pull


@extend_schema(tags=["Sync"])
class SyncView(APIView):
    """Pull y push offline. La lógica vive en `sync/services.py`."""

    throttle_scope = "sync"

    permission_classes = [IsAuthenticated]

    def _tenant(self, request):
        """Sin esto, filtrar por tenant=None degrada a tenant__isnull=True en
        vez de cortar, que es lo que hace el resto de las vistas."""
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "last_sync",
                OpenApiTypes.DATETIME,
                required=False,
                description="ISO 8601 con offset o Z: solo filas cambiadas después.",
            ),
            OpenApiParameter(
                "models",
                OpenApiTypes.STR,
                required=False,
                description="Claves separadas por coma para pedir solo esos modelos.",
            ),
        ],
        description=(
            "A lo sumo 500 filas por modelo. Si hay más, la respuesta trae "
            "`<key>_has_more` y `<key>_cursor`; repite el pull con `<key>_cursor`. "
            "`tools`, `suppliers`, `purchases` y `losses` son Profesional+: "
            "en un plan que no los abre viajan como `[]`."
        ),
    )
    def get(self, request):
        tenant = self._tenant(request)
        return Response(build_pull(tenant, request.user, request.query_params))

    def post(self, request):
        tenant = self._tenant(request)
        return Response(apply_push(request, tenant, request.data))
