from django.utils import timezone
from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import Animal
from .serializers import AnimalSerializer
from .services import get_filtered_animals


@extend_schema_view(
    list=extend_schema(
        tags=["Animals"],
        parameters=[
            OpenApiParameter("type", OpenApiTypes.STR, required=False,
                enum=["bovino", "porcino", "ovino", "caprino", "equino", "avicola", "otro"]),
            OpenApiParameter("health_status", OpenApiTypes.STR, required=False,
                enum=["sano", "enfermo", "en_tratamiento", "cuarentena", "fallecido"]),
            OpenApiParameter("location", OpenApiTypes.STR, required=False,
                enum=["porqueriza", "caballeriza", "establo_norte", "establo_sur", "aprisco", "gallinero"]),
            OpenApiParameter("weight_min", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("weight_max", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("price_min", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("price_max", OpenApiTypes.DECIMAL, required=False),
        ],
    ),
    create=extend_schema(tags=["Animals"]),
    retrieve=extend_schema(tags=["Animals"]),
    update=extend_schema(tags=["Animals"]),
    partial_update=extend_schema(tags=["Animals"]),
    destroy=extend_schema(tags=["Animals"]),
)
class AnimalViewSet(viewsets.ModelViewSet):
    serializer_class = AnimalSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Animal.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        queryset = get_filtered_animals(tenant, self.request.query_params)

        if self.request.query_params.get('new_month') == 'true':
            now = timezone.now()
            queryset = queryset.filter(
                created_at__year=now.year,
                created_at__month=now.month,
            )

        if self.request.query_params.get('exclude_dead') == 'true':
            queryset = queryset.exclude(health_status='fallecido')

        return queryset

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe un animal con este código en esta finca."}
            )
        log_action(self.request.user, "CREATE", "Animal", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Animal", instance.pk)
        super().perform_destroy(instance)

    @action(detail=False, methods=['post'], url_path='import')
    def bulk_import(self, request):
        records = request.data.get('records', [])
        if not isinstance(records, list) or not records:
            return Response({'detail': 'Se requiere una lista de registros.'}, status=400)

        created = 0
        errors  = []

        with transaction.atomic():
            savepoint = transaction.savepoint()
            for i, record in enumerate(records):
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        serializer.save(tenant=request.tenant)
                        created += 1
                    except Exception as e:
                        errors.append({'row': i + 1, 'detail': str(e)})
                else:
                    first_error = next(iter(serializer.errors.values()), ['Error'])[0]
                    errors.append({'row': i + 1, 'detail': str(first_error)})

            if errors and created == 0:
                transaction.savepoint_rollback(savepoint)
            else:
                transaction.savepoint_commit(savepoint)

        return Response({
            'created': created,
            'errors':  errors,
            'total':   len(records),
        }, status=201 if created > 0 else 400)
