import logging
from datetime import timedelta

from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_action

from .permissions import IsAdminOrOperator, IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly


# "System", not "Health": this is the infrastructure liveness probe that nginx and
# the deploy poll, not an animal-health resource like VaccineRecord.
@extend_schema(tags=["System"])
class HealthCheckView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        from django.db import connection
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            logger.exception("Health check: base de datos no disponible")
            return Response({"status": "db_error"}, status=503)
        return Response({"status": "ok"})

logger = logging.getLogger(__name__)
from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import DosisVacunacion, RegistroVacunacion, VaccineRecord, Vacuna
from .serializers import (
    DosisVacunacionSerializer,
    RegistroVacunacionSerializer,
    VaccineRecordSerializer,
    VacunaSerializer,
)
from .services import (
    get_filtered_dosis_vacunacion,
    get_filtered_registros_vacunacion,
    get_filtered_vaccine_records,
)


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

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        quantity_used = serializer.validated_data.pop('quantity_used', None)
        supply_used = serializer.validated_data.get('supply_used')

        save_kwargs = {"tenant": tenant}
        if request.user.role != "admin":
            save_kwargs["responsible"] = request.user

        with transaction.atomic():
            try:
                instance = serializer.save(**save_kwargs)
            except IntegrityError:
                raise ValidationError({"code": "Ya existe un registro con este código."}) from None
            log_action(request.user, "CREATE", "VaccineRecord", instance.pk)

            supply_info = None
            if supply_used and quantity_used:
                from inventory.services import decrease_supply_stock
                supply_info = decrease_supply_stock(
                    tenant, supply_used, quantity_used, 'vacuna_registrada', request.user
                )

        response_data = dict(serializer.data)
        if supply_info:
            response_data['supply_decreased'] = supply_info

        return Response(response_data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        if request.user.role != "admin" and "responsible" in request.data:
            raise PermissionDenied("Solo Admin puede cambiar el responsable.")
        return super().update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "VaccineRecord", instance.pk)
        instance.soft_delete()


@extend_schema_view(
    list=extend_schema(tags=["Vaccination (Legacy)"]),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    update=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class VacunaViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    Vaccination in the product runs on VaccineRecord (`/api/v1/health/vaccines/`).
    This parallel subsystem never had a consumer in the frontend. The class is
    kept so re-registering the route is a one-line change if that call is
    reversed; the models and their tables are untouched. See the TODO in
    config/api_router.py about deleting them for good.
    """

    serializer_class = VacunaSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = Vacuna.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return Vacuna.objects.for_tenant(tenant)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer.save(tenant=tenant)

    def perform_update(self, serializer):
        serializer.save()

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Vacuna", instance.pk)
        instance.delete()


@extend_schema_view(
    list=extend_schema(
        tags=["Vaccination (Legacy)"],
        parameters=[
            OpenApiParameter("animal_id", OpenApiTypes.UUID, required=False,
                description="Filtrar por UUID de animal."),
        ],
    ),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class RegistroVacunacionViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    See VacunaViewSet above for why.
    """

    serializer_class = RegistroVacunacionSerializer
    permission_classes = [IsAuthenticated, IsAdminOrOperator | IsSafeMethodOnly]
    queryset = RegistroVacunacion.objects.none()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_registros_vacunacion(tenant, self.request.query_params)

    def _check_edit_window(self, instance):
        if self.request.user.role == "admin":
            return
        if timezone.now() - instance.created_at > timedelta(minutes=10):
            raise PermissionDenied("Ventana de edición cerrada")

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save(tenant=tenant)
        log_action(request.user, "CREATE", "RegistroVacunacion", instance.pk)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_edit_window(instance)
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(request.user, "UPDATE", "RegistroVacunacion", instance.pk)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        self._check_edit_window(instance)
        log_action(self.request.user, "DELETE", "RegistroVacunacion", instance.pk)
        instance.delete()


@extend_schema_view(
    list=extend_schema(
        tags=["Vaccination (Legacy)"],
        parameters=[
            OpenApiParameter("animal_id", OpenApiTypes.UUID, required=False,
                description="Filtrar por UUID de animal."),
            OpenApiParameter("fecha_desde", OpenApiTypes.DATE, required=False,
                description="Fecha programada desde (YYYY-MM-DD)."),
            OpenApiParameter("fecha_hasta", OpenApiTypes.DATE, required=False,
                description="Fecha programada hasta (YYYY-MM-DD)."),
            OpenApiParameter("estado", OpenApiTypes.STR, required=False,
                enum=["programada", "aplicada", "cancelada"],
                description="Filtrar por estado."),
        ],
    ),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class DosisVacunacionViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    See VacunaViewSet above for why.
    """

    serializer_class = DosisVacunacionSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = DosisVacunacion.objects.none()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_dosis_vacunacion(tenant, self.request.query_params)

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save(tenant=tenant)
        log_action(request.user, "CREATE", "DosisVacunacion", instance.pk)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(request.user, "UPDATE", "DosisVacunacion", instance.pk)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        if instance.estado == DosisVacunacion.Estado.APLICADA:
            raise ValidationError({"detail": "No se puede eliminar una dosis ya aplicada."})
        log_action(self.request.user, "DELETE", "DosisVacunacion", instance.pk)
        instance.delete()
