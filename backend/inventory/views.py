import logging
from datetime import timedelta

from core.audit import log_action
from .permissions import IsAdminOrOperator, IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from core.permissions import IsProfessionalOrEnterprise

logger = logging.getLogger(__name__)
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from notifications.models import Notification
from decimal import Decimal, InvalidOperation

from .models import Supply, StockMovement, Tool
from .serializers import SupplySerializer, StockMovementSerializer, ToolSerializer
from .services import get_supply_queryset, get_supply_stats, get_tool_queryset

VALID_DECREASE_REASONS = {"vacuna_registrada", "produccion_registrada", "ajuste_manual"}


@extend_schema_view(
    list=extend_schema(
        tags=["Inventory"],
        parameters=[
            OpenApiParameter("low_stock", OpenApiTypes.STR, required=False,
                enum=["true"], description="Return only supplies below min_quantity."),
            OpenApiParameter("nombre", OpenApiTypes.STR, required=False),
            OpenApiParameter("categoria", OpenApiTypes.STR, required=False),
            OpenApiParameter("estado", OpenApiTypes.STR, required=False,
                enum=["ok", "bajo", "critico"]),
            OpenApiParameter("proveedor", OpenApiTypes.STR, required=False),
            OpenApiParameter("cantidad_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("cantidad_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("minimo_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("minimo_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("costo_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("costo_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("ultima_compra_after", OpenApiTypes.DATE, required=False),
            OpenApiParameter("ultima_compra_before", OpenApiTypes.DATE, required=False),
            OpenApiParameter("ordering", OpenApiTypes.STR, required=False),
        ],
    ),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class SupplyViewSet(viewsets.ModelViewSet):
    serializer_class = SupplySerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Supply.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_supply_queryset(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            with transaction.atomic():
                instance = serializer.save(tenant=tenant)
                if instance.quantity > 0:
                    StockMovement.objects.create(
                        tenant=tenant,
                        supply=instance,
                        user=self.request.user,
                        tipo=StockMovement.Tipo.ENTRADA,
                        cantidad=instance.quantity,
                        cantidad_anterior=0,
                        cantidad_nueva=instance.quantity,
                        reason=StockMovement.StockReason.INVENTARIO_INICIAL,
                    )
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe un insumo con este código."}
            )
        log_action(self.request.user, "CREATE", "Supply", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Supply", instance.pk)
        instance.soft_delete()

    @action(detail=False, methods=['post'], url_path='import',
            permission_classes=[IsAuthenticated, IsAdminRole])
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
                    except IntegrityError as e:
                        errors.append({'row': i + 1, 'detail': 'Código duplicado o restricción de unicidad.'})
                    except Exception as e:
                        logger.exception("Supply bulk import error at row %d", i + 1)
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

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=['post'], url_path='adjust-stock')
    def adjust_stock(self, request, pk=None):
        instance = self.get_object()
        tenant = request.tenant

        tipo = request.data.get('tipo')
        if tipo not in ('entrada', 'salida'):
            raise ValidationError({'tipo': 'Debe ser entrada o salida.'})

        try:
            cantidad = Decimal(str(request.data.get('cantidad', '')))
        except (InvalidOperation, ValueError):
            raise ValidationError({'cantidad': 'Debe ser un número válido.'})

        if cantidad <= 0:
            raise ValidationError({'cantidad': 'Debe ser mayor a 0.'})

        nota = request.data.get('nota', '') or ''

        with transaction.atomic():
            locked = Supply.objects.select_for_update().get(pk=instance.pk, tenant=tenant)
            cantidad_anterior = locked.quantity

            if tipo == 'entrada':
                cantidad_nueva = cantidad_anterior + cantidad
            else:
                cantidad_nueva = cantidad_anterior - cantidad
                if cantidad_nueva < 0:
                    raise ValidationError({
                        'cantidad': f'Stock insuficiente. Disponible: {float(cantidad_anterior)}.'
                    })

            locked.quantity = cantidad_nueva
            update_fields = ['quantity']
            if tipo == 'entrada':
                from django.utils import timezone
                locked.last_purchase = timezone.now().date()
                update_fields.append('last_purchase')
            locked.save(update_fields=update_fields)

            movement = StockMovement.objects.create(
                tenant=tenant,
                supply=locked,
                user=request.user,
                tipo=tipo,
                cantidad=cantidad,
                cantidad_anterior=cantidad_anterior,
                cantidad_nueva=cantidad_nueva,
                reason=StockMovement.StockReason.AJUSTE_MANUAL,
                nota=nota,
            )

            log_action(request.user, 'UPDATE', 'Supply', locked.pk)

            if locked.quantity <= locked.min_quantity:
                Notification.objects.create(
                    tenant=tenant,
                    recipient=request.user,
                    actor=request.user,
                    type=Notification.Type.STOCK_LOW,
                    message=(
                        f'Stock bajo: {locked.name} ({locked.code}) tiene '
                        f'{locked.quantity} {locked.unit} (mínimo: {locked.min_quantity})'
                    ),
                    metadata={
                        'model': 'supply',
                        'id': str(locked.id),
                        'name': locked.name,
                        'reason': StockMovement.StockReason.AJUSTE_MANUAL,
                    },
                )

        return Response({
            'supply': SupplySerializer(locked, context={'request': request}).data,
            'movement': StockMovementSerializer(movement).data,
        })

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=['get'], url_path='movements')
    def movements(self, request, pk=None):
        from core.pagination import FlexiblePageNumberPagination
        instance = self.get_object()
        qs = StockMovement.objects.filter(
            supply=instance, tenant=request.tenant
        ).select_related('user').order_by('-created_at')
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response(StockMovementSerializer(page, many=True).data)

    @extend_schema(tags=["Inventory"])
    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return Response(get_supply_stats(tenant))

    @extend_schema(tags=["Inventory"])
    @action(detail=False, methods=['post'], url_path='bulk-delete')
    def bulk_delete(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        ids = request.data.get('ids', [])
        if not isinstance(ids, list) or not ids:
            raise ValidationError({"detail": "Se requiere una lista de ids."})

        qs = Supply.objects.for_tenant(tenant).filter(pk__in=ids, deleted_at__isnull=True)
        found_ids = set(str(s.pk) for s in qs)
        requested_ids = set(str(i) for i in ids)

        if found_ids != requested_ids:
            missing = requested_ids - found_ids
            raise ValidationError({"detail": f"IDs no encontrados: {list(missing)}"})

        instances = list(qs)
        with transaction.atomic():
            for instance in instances:
                instance.soft_delete()

        return Response({
            "deleted_count": len(instances),
            "message": f"{len(instances)} insumo(s) eliminado(s) exitosamente.",
        })

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=['post'], url_path='decrease-stock')
    def decrease_stock(self, request, pk=None):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        instance = self.get_object()

        quantity = request.data.get('quantity')
        reason = request.data.get('reason')

        if quantity is None:
            raise ValidationError({"quantity": "Este campo es requerido."})

        try:
            quantity = int(quantity) if isinstance(quantity, str) else quantity
            quantity = float(quantity)
        except (TypeError, ValueError):
            raise ValidationError({"quantity": "Debe ser un número válido."})

        if quantity <= 0:
            raise ValidationError({"quantity": "Debe ser mayor a 0."})

        if reason not in VALID_DECREASE_REASONS:
            raise ValidationError({
                "reason": f"Razón inválida. Opciones: {sorted(VALID_DECREASE_REASONS)}"
            })

        with transaction.atomic():
            locked = Supply.objects.select_for_update().get(pk=instance.pk, tenant=tenant)
            cantidad_anterior = locked.quantity
            cantidad_nueva = cantidad_anterior - Decimal(str(quantity))

            if cantidad_nueva < 0:
                return Response(
                    {
                        "detail": (
                            f"Stock insuficiente para descontar {quantity} {locked.unit} de "
                            f"'{locked.name}'. Disponible: {float(cantidad_anterior)} {locked.unit}."
                        ),
                        "available": float(cantidad_anterior),
                        "requested": quantity,
                        "unit": locked.unit,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            locked.quantity = cantidad_nueva
            locked.save(update_fields=['quantity'])

            movement = StockMovement.objects.create(
                tenant=tenant,
                supply=locked,
                user=request.user,
                tipo='salida',
                cantidad=Decimal(str(quantity)),
                cantidad_anterior=cantidad_anterior,
                cantidad_nueva=cantidad_nueva,
                nota=reason,
            )

            log_action(request.user, "UPDATE", "Supply", locked.pk)

            if locked.quantity <= locked.min_quantity:
                Notification.objects.create(
                    tenant=tenant,
                    recipient=request.user,
                    actor=request.user,
                    type=Notification.Type.STOCK_LOW,
                    message=(
                        f'Stock bajo: {locked.name} ({locked.code}) tiene '
                        f'{locked.quantity} {locked.unit} (mínimo: {locked.min_quantity})'
                    ),
                    metadata={
                        'model': 'supply',
                        'id': str(locked.id),
                        'name': locked.name,
                        'reason': reason,
                    },
                )

        return Response({
            "id": str(locked.id),
            "cantidad_anterior": float(cantidad_anterior),
            "cantidad_nueva": float(locked.quantity),
            "quantity_decreased": quantity,
            "movement": StockMovementSerializer(movement).data,
            "message": "Stock descontado exitosamente",
        })


@extend_schema_view(
    list=extend_schema(tags=["Inventory"]),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class ToolViewSet(viewsets.ModelViewSet):
    serializer_class = ToolSerializer
    permission_classes = [
        IsAuthenticated,
        IsProfessionalOrEnterprise,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Tool.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_tool_queryset(tenant)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe una herramienta con este código."}
            )
        log_action(self.request.user, "CREATE", "Tool", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Tool", instance.pk)
        instance.soft_delete()

    @action(detail=False, methods=['post'], url_path='import',
            permission_classes=[IsAuthenticated, IsAdminRole])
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
                    except IntegrityError as e:
                        errors.append({'row': i + 1, 'detail': 'Código duplicado o restricción de unicidad.'})
                    except Exception as e:
                        logger.exception("Tool bulk import error at row %d", i + 1)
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


@extend_schema_view(
    list=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class StockMovementViewSet(viewsets.ModelViewSet):
    """
    PATCH: update nota/reason only (non-financial fields).
    DELETE: reverses the stock delta and removes the record.
    Operators: 10-minute edit window. Admins: unrestricted.
    """
    serializer_class = StockMovementSerializer
    permission_classes = [IsAuthenticated, IsAdminOrOperator | IsSafeMethodOnly]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    queryset = StockMovement.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return (
            StockMovement.objects
            .filter(tenant=tenant)
            .select_related("user", "supply")
            .order_by("-created_at")
        )

    def _check_edit_window(self, instance):
        if self.request.user.role == "admin":
            return
        if timezone.now() - instance.created_at > timedelta(minutes=10):
            raise PermissionDenied("Ventana de edición cerrada")

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_edit_window(instance)
        allowed = {"nota", "reason"}
        update_fields = []
        for field in allowed:
            if field in request.data:
                setattr(instance, field, request.data[field])
                update_fields.append(field)
        if update_fields:
            instance.save(update_fields=update_fields)
            log_action(request.user, "UPDATE", "StockMovement", instance.pk)
        return Response(self.get_serializer(instance).data)

    def perform_destroy(self, instance):
        self._check_edit_window(instance)
        with transaction.atomic():
            supply = Supply.objects.select_for_update().get(pk=instance.supply_id)
            if instance.tipo == StockMovement.Tipo.ENTRADA:
                nueva_cantidad = supply.quantity - instance.cantidad
                if nueva_cantidad < 0:
                    raise ValidationError({
                        "detail": (
                            f"No se puede eliminar: el stock resultante sería negativo "
                            f"({nueva_cantidad} {supply.unit})."
                        )
                    })
            else:
                nueva_cantidad = supply.quantity + instance.cantidad
            supply.quantity = nueva_cantidad
            supply.save(update_fields=["quantity"])
            log_action(self.request.user, "DELETE", "StockMovement", instance.pk)
            instance.delete()

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["post"], url_path="invertir")
    def invertir(self, request, pk=None):
        """
        Crea movimiento opuesto al indicado.
        Entrada → Salida / Salida → Entrada.
        Valida stock suficiente si el movimiento inverso es una salida.
        """
        original = self.get_object()
        tenant = request.tenant
        tipo_inverso = (
            StockMovement.Tipo.SALIDA
            if original.tipo == StockMovement.Tipo.ENTRADA
            else StockMovement.Tipo.ENTRADA
        )

        with transaction.atomic():
            supply = Supply.objects.select_for_update().get(
                pk=original.supply_id, tenant=tenant
            )
            cantidad_anterior = supply.quantity

            if tipo_inverso == StockMovement.Tipo.SALIDA:
                cantidad_nueva = cantidad_anterior - original.cantidad
                if cantidad_nueva < 0:
                    raise ValidationError({
                        "detail": (
                            f"Stock insuficiente para invertir: disponible "
                            f"{float(cantidad_anterior)} {supply.unit}, "
                            f"se requieren {float(original.cantidad)} {supply.unit}."
                        ),
                        "available": float(cantidad_anterior),
                        "requested": float(original.cantidad),
                    })
            else:
                cantidad_nueva = cantidad_anterior + original.cantidad

            supply.quantity = cantidad_nueva
            supply.save(update_fields=["quantity"])

            nuevo = StockMovement.objects.create(
                tenant=tenant,
                supply=supply,
                user=request.user,
                tipo=tipo_inverso,
                cantidad=original.cantidad,
                cantidad_anterior=cantidad_anterior,
                cantidad_nueva=cantidad_nueva,
                reason=StockMovement.StockReason.AJUSTE_MANUAL,
                nota=f"Inversión de movimiento {original.pk}",
            )
            log_action(request.user, "CREATE", "StockMovement", nuevo.pk)

        return Response(
            StockMovementSerializer(nuevo).data,
            status=status.HTTP_201_CREATED,
        )
