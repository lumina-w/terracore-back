import logging

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.audit import log_action
from core.mixins import VersionedUpdateMixin, next_version
from core.permissions import IsProfessionalOrEnterprise
from core.spreadsheet import BoundedImportJSONParser, import_records
from core.validators import parse_quantity
from facilities.services import (
    apply_import_facility,
    resolve_facility,
    scope_to_permitted_facilities,
)
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance
from inventory.permissions import (
    IsAdminOrOperator,
    IsAdminRole,
    IsOperatorOrAbove,
    IsSafeMethodOnly,
)
from inventory.serializers import (
    StockMovementSerializer,
    SupplySerializer,
    ToolMaintenanceSerializer,
    ToolSerializer,
)
from inventory.services import (
    IMPORT_ROW_ERROR,
    InsufficientStockError,
    check_can_modify_movement,
    create_supply,
    get_stock_movement_queryset,
    get_supply_queryset,
    get_supply_stats,
    get_tool_queryset,
    refresh_tool_summary,
    validate_movement_update,
)

logger = logging.getLogger(__name__)

DECREASE_REASON_MAP = {
    "vacuna_registrada": StockMovement.StockReason.VACUNA_REGISTRADA,
    "produccion_registrada": StockMovement.StockReason.PRODUCCION_REGISTRADA,
    "ajuste_manual": StockMovement.StockReason.AJUSTE_MANUAL,
}


def _bulk_soft_delete(request, model, audit_name, done_text):
    """Soft-delete every id in `ids`, all or none, with one audit line per row.

    Same cut as the listing: a row of a facility the user is not allowed into
    counts as not found, so its id cannot be deleted blind.
    """
    tenant = request.tenant
    if tenant is None:
        raise PermissionDenied("Tenant no identificado.")

    ids = request.data.get("ids", [])
    if not isinstance(ids, list) or not ids:
        raise ValidationError({"detail": "Se requiere una lista de ids."})

    qs = scope_to_permitted_facilities(
        model.objects.for_tenant(tenant).filter(pk__in=ids, deleted_at__isnull=True),
        request.user,
    )
    found_ids = set(str(row.pk) for row in qs)
    requested_ids = set(str(i) for i in ids)
    if found_ids != requested_ids:
        missing = requested_ids - found_ids
        raise ValidationError({"detail": f"IDs no encontrados: {list(missing)}"})

    instances = list(qs)
    with transaction.atomic():
        for instance in instances:
            instance.soft_delete()
    # Logged only once every delete is saved, the same line a single DELETE leaves.
    for instance in instances:
        log_action(request.user, "DELETE", audit_name, instance.pk)

    return Response(
        {
            "deleted_count": len(instances),
            "message": f"{len(instances)} {done_text} exitosamente.",
        }
    )


@extend_schema_view(
    list=extend_schema(
        tags=["Inventory"],
        parameters=[
            OpenApiParameter(
                "low_stock",
                OpenApiTypes.STR,
                required=False,
                enum=["true"],
                description="Return only supplies below min_quantity.",
            ),
            OpenApiParameter("name", OpenApiTypes.STR, required=False),
            OpenApiParameter("category", OpenApiTypes.STR, required=False),
            OpenApiParameter(
                "status", OpenApiTypes.STR, required=False, enum=["ok", "bajo", "critico"]
            ),
            OpenApiParameter("supplier", OpenApiTypes.STR, required=False),
            OpenApiParameter("quantity_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("quantity_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("min_quantity_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("min_quantity_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("cost_min", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("cost_max", OpenApiTypes.NUMBER, required=False),
            OpenApiParameter("last_purchase_after", OpenApiTypes.DATE, required=False),
            OpenApiParameter("last_purchase_before", OpenApiTypes.DATE, required=False),
            OpenApiParameter("ordering", OpenApiTypes.STR, required=False),
        ],
    ),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class SupplyViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    throttle_scope = None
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
        return get_supply_queryset(tenant, self.request.query_params, self.request.user)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = create_supply(serializer, tenant, self.request.user)
        except IntegrityError:
            raise ValidationError(
                {"name": "Ya existe un insumo con ese nombre en esta sede."}
            ) from None
        log_action(self.request.user, "CREATE", "Supply", instance.pk)

    def perform_update(self, serializer):
        try:
            super().perform_update(serializer)
        except IntegrityError:
            raise ValidationError(
                {"name": "Ya existe un insumo con ese nombre en esta sede."}
            ) from None

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Supply", instance.pk)
        instance.soft_delete()

    @extend_schema(tags=["Inventory"])
    @action(
        detail=False,
        methods=["post"],
        url_path="import",
        parser_classes=[BoundedImportJSONParser, MultiPartParser],
        throttle_scope="bulk_import",
        permission_classes=[IsAuthenticated, IsAdminRole],
    )
    def bulk_import(self, request):
        records = import_records(request, self.get_serializer())
        records = apply_import_facility(records, request.data.get("facility"))

        created = 0
        errors = []

        with transaction.atomic():
            savepoint = transaction.savepoint()
            for i, record in enumerate(records):
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        create_supply(serializer, request.tenant, request.user)
                        created += 1
                    except IntegrityError:
                        errors.append(
                            {
                                "row": i + 1,
                                "detail": "Ya existe un insumo con ese nombre en esta sede.",
                            }
                        )
                    except Exception:
                        logger.exception("Supply bulk import error at row %d", i + 1)
                        errors.append({"row": i + 1, "detail": IMPORT_ROW_ERROR})
                else:
                    first_error = next(iter(serializer.errors.values()), ["Error"])[0]
                    errors.append({"row": i + 1, "detail": str(first_error)})

            if errors and created == 0:
                transaction.savepoint_rollback(savepoint)
            else:
                transaction.savepoint_commit(savepoint)

        return Response(
            {
                "created": created,
                "errors": errors,
                "total": len(records),
            },
            status=201 if created > 0 else 400,
        )

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["post"], url_path="adjust-stock")
    def adjust_stock(self, request, pk=None):
        instance = self.get_object()
        tenant = request.tenant

        tipo = request.data.get("tipo")
        if tipo not in ("entrada", "salida"):
            raise ValidationError({"tipo": "Debe ser entrada o salida."})

        cantidad = parse_quantity(request.data.get("cantidad"), "cantidad")

        nota = request.data.get("nota", "") or ""

        with transaction.atomic():
            locked = Supply.objects.select_for_update().get(pk=instance.pk, tenant=tenant)
            cantidad_anterior = locked.quantity

            if tipo == "entrada":
                cantidad_nueva = cantidad_anterior + cantidad
            else:
                cantidad_nueva = cantidad_anterior - cantidad
                if cantidad_nueva < 0:
                    raise ValidationError(
                        {"cantidad": f"Stock insuficiente. Disponible: {float(cantidad_anterior)}."}
                    )

            locked.quantity = cantidad_nueva
            # Ajustar el stock es editar el insumo: sube `version` (y
            # `updated_at`, para que el pull de /sync/ lo entregue), o un
            # cliente offline con la copia vieja la pisaría sin conflicto.
            locked.version = next_version()
            update_fields = ["quantity", "version", "updated_at"]
            if tipo == "entrada":
                from django.utils import timezone

                locked.last_purchase = timezone.now().date()
                update_fields.append("last_purchase")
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
                # Una entrada es stock que se pagó: gasto de insumos al costo
                # unitario de hoy. Una salida no mueve dinero.
                unit_cost=locked.unit_cost if tipo == "entrada" else None,
            )

            log_action(request.user, "UPDATE", "Supply", locked.pk)

        return Response(
            {
                "supply": SupplySerializer(locked, context={"request": request}).data,
                "movement": StockMovementSerializer(movement).data,
            }
        )

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["post"], url_path="sell")
    def sell(self, request, pk=None):
        instance = self.get_object()
        quantity = parse_quantity(request.data.get("quantity"), "quantity")
        price = parse_quantity(request.data.get("unit_price"), "unit_price")
        if price < 0:
            raise ValidationError({"unit_price": "El precio no puede ser negativo."})
        sale_date = request.data.get("sale_date") or timezone.localdate()
        with transaction.atomic():
            locked = Supply.objects.select_for_update().get(pk=instance.pk, tenant=request.tenant)
            if quantity > locked.quantity:
                raise ValidationError(
                    {"quantity": f"Stock insuficiente. Disponible: {locked.quantity}."}
                )
            previous = locked.quantity
            locked.quantity = previous - quantity
            locked.version = next_version()
            locked.save(update_fields=["quantity", "version", "updated_at"])
            movement = StockMovement.objects.create(
                tenant=request.tenant,
                supply=locked,
                user=request.user,
                tipo=StockMovement.Tipo.SALIDA,
                cantidad=quantity,
                cantidad_anterior=previous,
                cantidad_nueva=locked.quantity,
                reason=StockMovement.StockReason.VENTA,
                nota=request.data.get("nota", "") or "",
                sale_date=sale_date,
                sale_unit_price=price,
                sale_total=quantity * price,
                sale_customer=request.data.get("customer", "") or "",
            )
            log_action(request.user, "UPDATE", "Supply", locked.pk)
        return Response(
            {
                "supply": SupplySerializer(locked, context={"request": request}).data,
                "movement": StockMovementSerializer(movement).data,
            }
        )

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["get"], url_path="movements")
    def movements(self, request, pk=None):
        from core.pagination import FlexiblePageNumberPagination

        instance = self.get_object()
        qs = (
            StockMovement.objects.filter(supply=instance, tenant=request.tenant)
            .select_related("user", "supply")
            .order_by("-created_at")
        )
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response(StockMovementSerializer(page, many=True).data)

    @extend_schema(
        tags=["Inventory"],
        parameters=[
            OpenApiParameter(
                "facility",
                OpenApiTypes.UUID,
                required=False,
                description="Only supplies of this facility. Without it: every permitted facility.",
            ),
        ],
    )
    @action(detail=False, methods=["get"], url_path="stats", throttle_scope="costly_read")
    def stats(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return Response(get_supply_stats(tenant, request.user, request.query_params))

    # Solo Admin, igual que el DELETE individual: `IsOperatorOrAbove` deja fuera
    # el método DELETE, pero esta acción es un POST y lo dejaba pasar.
    @extend_schema(tags=["Inventory"])
    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-delete",
        throttle_scope="bulk_operation",
        permission_classes=[IsAuthenticated, IsAdminRole],
    )
    def bulk_delete(self, request):
        return _bulk_soft_delete(request, Supply, "Supply", "insumo(s) eliminado(s)")

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["post"], url_path="decrease-stock")
    def decrease_stock(self, request, pk=None):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        instance = self.get_object()

        quantity = request.data.get("quantity")
        reason = request.data.get("reason")
        nota = request.data.get("nota") or ""
        if not isinstance(nota, str):
            raise ValidationError({"nota": "La nota debe ser texto."})

        if quantity is None:
            raise ValidationError({"quantity": "Este campo es requerido."})

        # Decimal, no float: acepta 0.5 o 1.25 y suma sin error de coma flotante.
        quantity = parse_quantity(quantity, "quantity")

        if reason not in DECREASE_REASON_MAP:
            raise ValidationError(
                {"reason": f"Razón inválida. Opciones: {sorted(DECREASE_REASON_MAP)}"}
            )

        with transaction.atomic():
            locked = Supply.objects.select_for_update().get(pk=instance.pk, tenant=tenant)
            cantidad_anterior = locked.quantity
            cantidad_nueva = cantidad_anterior - quantity

            if cantidad_nueva < 0:
                return Response(
                    {
                        "detail": (
                            f"Stock insuficiente para descontar {float(quantity)} {locked.unit} de "
                            f"'{locked.name}'. Disponible: {float(cantidad_anterior)} {locked.unit}."
                        ),
                        "available": float(cantidad_anterior),
                        "requested": float(quantity),
                        "unit": locked.unit,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            locked.quantity = cantidad_nueva
            # Igual que adjust-stock: edita el insumo, así que sube `version`.
            locked.version = next_version()
            locked.save(update_fields=["quantity", "version", "updated_at"])

            movement = StockMovement.objects.create(
                tenant=tenant,
                supply=locked,
                user=request.user,
                tipo="salida",
                cantidad=quantity,
                cantidad_anterior=cantidad_anterior,
                cantidad_nueva=cantidad_nueva,
                reason=DECREASE_REASON_MAP[reason],
                nota=nota,
            )

            log_action(request.user, "UPDATE", "Supply", locked.pk)

        return Response(
            {
                "id": str(locked.id),
                "cantidad_anterior": float(cantidad_anterior),
                "cantidad_nueva": float(locked.quantity),
                "version": locked.version,
                "quantity_decreased": float(quantity),
                "movement": StockMovementSerializer(movement).data,
                "message": "Stock descontado exitosamente",
            }
        )


@extend_schema_view(
    list=extend_schema(tags=["Inventory"]),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class ToolViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    throttle_scope = None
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
        return get_tool_queryset(tenant, self.request.query_params, self.request.user)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError({"code": "Ya existe una herramienta con este código."}) from None
        log_action(self.request.user, "CREATE", "Tool", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Tool", instance.pk)
        instance.soft_delete()

    # Admin only, like the single DELETE, and still Profesional or above: an
    # action's own permission_classes replace the viewset's.
    @extend_schema(tags=["Inventory"])
    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-delete",
        throttle_scope="bulk_operation",
        permission_classes=[IsAuthenticated, IsProfessionalOrEnterprise, IsAdminRole],
    )
    def bulk_delete(self, request):
        return _bulk_soft_delete(request, Tool, "Tool", "herramienta(s) eliminada(s)")

    @extend_schema(tags=["Inventory"])
    @action(
        detail=False,
        methods=["post"],
        url_path="import",
        parser_classes=[BoundedImportJSONParser, MultiPartParser],
        throttle_scope="bulk_import",
        permission_classes=[IsAuthenticated, IsProfessionalOrEnterprise, IsAdminRole],
    )
    def bulk_import(self, request):
        records = import_records(request, self.get_serializer())
        records = apply_import_facility(records, request.data.get("facility"))

        created = 0
        errors = []

        with transaction.atomic():
            savepoint = transaction.savepoint()
            for i, record in enumerate(records):
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        serializer.save(tenant=request.tenant)
                        created += 1
                    except IntegrityError:
                        errors.append(
                            {"row": i + 1, "detail": "Código duplicado o restricción de unicidad."}
                        )
                    except Exception:
                        logger.exception("Tool bulk import error at row %d", i + 1)
                        errors.append({"row": i + 1, "detail": IMPORT_ROW_ERROR})
                else:
                    first_error = next(iter(serializer.errors.values()), ["Error"])[0]
                    errors.append({"row": i + 1, "detail": str(first_error)})

            if errors and created == 0:
                transaction.savepoint_rollback(savepoint)
            else:
                transaction.savepoint_commit(savepoint)

        return Response(
            {
                "created": created,
                "errors": errors,
                "total": len(records),
            },
            status=201 if created > 0 else 400,
        )


@extend_schema_view(
    list=extend_schema(
        tags=["Inventory"],
        parameters=[
            OpenApiParameter(
                "facility",
                OpenApiTypes.UUID,
                required=False,
                description="Only movements of supplies in this facility.",
            ),
        ],
    ),
    retrieve=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class StockMovementViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    PATCH: update nota/reason only (non-financial fields).
    DELETE: reverses the stock delta and removes the record.
    Operators: only their own movements, within a 10-minute window (PATCH,
    DELETE and reverse). Admins: unrestricted.

    There is no create: a movement is only born from adjust-stock,
    decrease-stock, reverse or a new supply, so `POST /movements/` is a 405.
    """

    serializer_class = StockMovementSerializer
    permission_classes = [IsAuthenticated, IsAdminOrOperator | IsSafeMethodOnly]
    # "post" stays for the reverse action; the list route has no create to map.
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    queryset = StockMovement.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_stock_movement_queryset(tenant, self.request.query_params, self.request.user)

    def _check_edit_window(self, instance):
        check_can_modify_movement(self.request.user, instance, now=timezone.now())

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_edit_window(instance)
        validate_movement_update(request.data)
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
                    raise ValidationError(
                        {
                            "detail": (
                                f"No se puede eliminar: el stock resultante sería negativo "
                                f"({nueva_cantidad} {supply.unit})."
                            )
                        }
                    )
            else:
                nueva_cantidad = supply.quantity + instance.cantidad
            supply.quantity = nueva_cantidad
            # Reescribe el stock del insumo como adjust-stock: sube su `version`.
            supply.version = next_version()
            supply.save(update_fields=["quantity", "version", "updated_at"])
            log_action(self.request.user, "DELETE", "StockMovement", instance.pk)
            instance.delete()

    @extend_schema(tags=["Inventory"])
    @action(detail=True, methods=["post"], url_path="reverse", url_name="reverse")
    def reverse_movement(self, request, pk=None):
        """
        Crea movimiento opuesto al indicado.
        Entrada → Salida / Salida → Entrada.
        Valida stock suficiente si el movimiento inverso es una salida.
        """
        original = self.get_object()
        self._check_edit_window(original)
        tenant = request.tenant
        tipo_inverso = (
            StockMovement.Tipo.SALIDA
            if original.tipo == StockMovement.Tipo.ENTRADA
            else StockMovement.Tipo.ENTRADA
        )

        with transaction.atomic():
            supply = Supply.objects.select_for_update().get(pk=original.supply_id, tenant=tenant)
            cantidad_anterior = supply.quantity

            if tipo_inverso == StockMovement.Tipo.SALIDA:
                cantidad_nueva = cantidad_anterior - original.cantidad
                if cantidad_nueva < 0:
                    # Caso 3 del contrato, igual que `decrease_supply_stock`: con
                    # `ValidationError({...})` DRF pasaba `available` y `requested`
                    # a texto ("5.0") en vez de números.
                    raise InsufficientStockError(
                        (
                            f"Stock insuficiente para invertir: disponible "
                            f"{float(cantidad_anterior)} {supply.unit}, "
                            f"se requieren {float(original.cantidad)} {supply.unit}."
                        ),
                        available=float(cantidad_anterior),
                        requested=float(original.cantidad),
                        unit=supply.unit,
                    )
            else:
                cantidad_nueva = cantidad_anterior + original.cantidad

            supply.quantity = cantidad_nueva
            # Reescribe el stock del insumo como adjust-stock: sube su `version`.
            supply.version = next_version()
            supply.save(update_fields=["quantity", "version", "updated_at"])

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
                # Invertir una entrada con costo devuelve ese gasto (la salida lleva
                # el mismo costo y resta). Invertir una salida no es una compra.
                unit_cost=(
                    original.unit_cost if original.tipo == StockMovement.Tipo.ENTRADA else None
                ),
            )
            log_action(request.user, "CREATE", "StockMovement", nuevo.pk)

        return Response(
            StockMovementSerializer(nuevo).data,
            status=status.HTTP_201_CREATED,
        )


class ToolMaintenanceViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    """The maintenance history of the tools (`?tool=<id>` for one tool).

    Same access as the tools: Profesional and above, an operator records and
    edits, only an administrator deletes. Each change moves the tool's last
    maintenance and cost to its latest live one.
    """

    serializer_class = ToolMaintenanceSerializer
    permission_classes = [
        IsAuthenticated,
        IsProfessionalOrEnterprise,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = ToolMaintenance.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        qs = ToolMaintenance.objects.for_tenant(tenant).filter(
            deleted_at__isnull=True, tool__deleted_at__isnull=True
        )
        qs = scope_to_permitted_facilities(qs, self.request.user, field="tool__facility")
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(tool__facility=facility)
        if tool := self.request.query_params.get("tool"):
            qs = qs.filter(tool_id=tool)
        return qs.select_related("created_by")

    def perform_create(self, serializer):
        instance = serializer.save(tenant=self.request.tenant, created_by=self.request.user)
        refresh_tool_summary(instance.tool)
        log_action(self.request.user, "CREATE", "ToolMaintenance", instance.pk)

    def perform_update(self, serializer):
        previous_tool = serializer.instance.tool
        super().perform_update(serializer)
        refresh_tool_summary(serializer.instance.tool)
        if previous_tool.pk != serializer.instance.tool_id:
            refresh_tool_summary(previous_tool)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "ToolMaintenance", instance.pk)
        instance.soft_delete()
        refresh_tool_summary(instance.tool)
