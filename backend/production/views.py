import logging
from decimal import Decimal

from django.db import IntegrityError, transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.audit import log_action
from core.mixins import VersionedUpdateMixin
from core.spreadsheet import BoundedImportJSONParser, import_records
from facilities.services import (
    apply_import_facility,
    resolve_facility,
    scope_to_permitted_facilities,
)
from inventory.models import Supply
from inventory.services import IMPORT_ROW_ERROR
from production.models import BatchMovement, ProductionBatch
from production.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from production.serializers import BatchMovementSerializer, ProductionBatchSerializer
from production.services import (
    consume_supply_for_batch,
    delete_batch,
    delete_batch_movement,
    get_consumable_supply,
    get_filtered_batches,
    group_insufficient_supplies,
    record_batch_movement,
    resolve_import_origin,
    update_batch,
    void_batch,
)

logger = logging.getLogger(__name__)


@extend_schema_view(
    list=extend_schema(
        tags=["Production"],
        parameters=[
            OpenApiParameter(
                "product_type",
                OpenApiTypes.STR,
                required=False,
                enum=ProductionBatch.ProductType.values,
            ),
            OpenApiParameter(
                "category_group",
                OpenApiTypes.STR,
                required=False,
                enum=["ganaderia", "cultivos"],
                description=(
                    "Half of the operation the batch belongs to. Omitting it "
                    "returns both, which is the historical behaviour."
                ),
            ),
            OpenApiParameter(
                "date__gte",
                OpenApiTypes.DATE,
                required=False,
                description="Batches on or after this date (YYYY-MM-DD).",
            ),
            OpenApiParameter(
                "date__lte",
                OpenApiTypes.DATE,
                required=False,
                description="Batches on or before this date (YYYY-MM-DD).",
            ),
        ],
    ),
    create=extend_schema(tags=["Production"]),
    retrieve=extend_schema(tags=["Production"]),
    update=extend_schema(tags=["Production"]),
    partial_update=extend_schema(tags=["Production"]),
    destroy=extend_schema(tags=["Production"]),
)
class ProductionBatchViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    throttle_scope = None
    serializer_class = ProductionBatchSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = ProductionBatch.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_batches(tenant, self.request.query_params, self.request.user)

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        supplies_used = serializer.validated_data.get("supplies_used", [])

        # Collect supply instances for items that specify a supply_id
        supply_items = []
        for item in supplies_used:
            supply_id = item.get("supply_id")
            if supply_id:
                try:
                    supply = get_consumable_supply(tenant, supply_id, request.user)
                except Supply.DoesNotExist:
                    raise ValidationError(
                        {"detail": f"El insumo con ID {supply_id} no existe en tu inventario."}
                    ) from None
                supply_items.append((supply, Decimal(str(item["quantity"]))))

        # Pre-validate all stocks before entering the transaction. Se agrupa
        # por insumo primero: un mismo insumo repetido en dos líneas se valida
        # contra la suma de sus cantidades, no línea por línea.
        if supply_items:
            insufficient = group_insufficient_supplies(supply_items)
            if insufficient:
                return Response(
                    {
                        "detail": (
                            "Stock insuficiente para uno o más insumos requeridos en el lote. "
                            "Revisa las cantidades disponibles antes de registrar la producción."
                        ),
                        "insufficient_supplies": insufficient,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        save_kwargs = {"tenant": tenant}
        if request.user.role != "admin":
            save_kwargs["responsible"] = request.user

        with transaction.atomic():
            try:
                instance = serializer.save(**save_kwargs)
            except IntegrityError:
                raise ValidationError(
                    {"batch_code": "Ya existe un lote con este código."}
                ) from None
            log_action(request.user, "CREATE", "ProductionBatch", instance.pk)

            supply_decreases = []
            costs = {
                str(item.get("supply_id")): item.get("unit_cost")
                for item in instance.supplies_used or []
                if isinstance(item, dict) and item.get("supply_id")
            }
            for supply, qty in supply_items:
                cost = costs.get(str(supply.pk))
                info = consume_supply_for_batch(
                    tenant,
                    supply,
                    qty,
                    request.user,
                    instance,
                    unit_cost=Decimal(str(cost)) if cost is not None else None,
                )
                supply_decreases.append(info)

        response_data = dict(serializer.data)
        if supply_decreases:
            response_data["insumos_descuentos"] = supply_decreases

        return Response(response_data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        if request.user.role != "admin" and "responsible" in request.data:
            raise PermissionDenied("Solo Admin puede cambiar el responsable.")
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        # El stock sigue al lote: lo que cambia en `supplies_used` se descuenta o
        # se devuelve en la misma transacción que el guardado (`update_batch`).
        update_batch(serializer, self.request.tenant, self.request.user)

    def perform_destroy(self, instance):
        # Devuelve a los insumos lo que el lote tenía descontado, en la misma
        # transacción que el borrado (`delete_batch`).
        delete_batch(self.request.tenant, instance, self.request.user)
        log_action(self.request.user, "DELETE", "ProductionBatch", instance.pk)

    # Solo Admin, igual que el DELETE individual: `IsOperatorOrAbove` deja fuera
    # el método DELETE, pero esta acción es un POST y lo dejaba pasar.
    @extend_schema(tags=["Production"])
    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-delete",
        throttle_scope="bulk_operation",
        permission_classes=[IsAuthenticated, IsAdminRole],
    )
    def bulk_delete(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        ids = request.data.get("ids", [])
        if not isinstance(ids, list) or not ids:
            raise ValidationError({"detail": "Se requiere una lista de ids."})

        qs = ProductionBatch.objects.filter(tenant=tenant, pk__in=ids, deleted_at__isnull=True)
        # Same cut as the list: a batch of a facility the user may not see is
        # reported as not found, never deleted.
        qs = scope_to_permitted_facilities(qs, request.user)
        found_ids = set(str(b.pk) for b in qs)
        requested_ids = set(str(i) for i in ids)

        if found_ids != requested_ids:
            missing = requested_ids - found_ids
            raise ValidationError({"detail": f"IDs no encontrados: {list(missing)}"})

        instances = list(qs)
        # Todo o nada, stock incluido: cada lote devuelve lo que tenía descontado
        # en la misma transacción en la que se borran todos (`delete_batch`).
        with transaction.atomic():
            for instance in instances:
                delete_batch(tenant, instance, request.user)
        # Una línea de auditoría por lote, la misma que deja el DELETE
        # individual, y solo cuando el borrado de todos ya quedó guardado.
        for instance in instances:
            log_action(request.user, "DELETE", "ProductionBatch", instance.pk)

        return Response(
            {
                "deleted_count": len(instances),
                "message": f"{len(instances)} lote(s) eliminado(s) exitosamente.",
            }
        )

    @extend_schema(tags=["Production"])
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
                record = resolve_import_origin(request.tenant, record)
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        serializer.save(tenant=request.tenant)
                        created += 1
                    except IntegrityError:
                        errors.append(
                            {
                                "row": i + 1,
                                "detail": "Código de lote duplicado o restricción de unicidad.",
                            }
                        )
                    except Exception:
                        # El texto de la excepción no sale al cliente: puede
                        # nombrar tablas, columnas o valores internos.
                        logger.exception("Production bulk import error at row %d", i + 1)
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

    # Admin only, like deleting: the viewset's `IsOperatorOrAbove` lets an
    # operator through because voiding is a POST, not a DELETE.
    @extend_schema(tags=["Production"])
    @action(
        detail=True,
        methods=["post"],
        url_path="void",
        permission_classes=[IsAuthenticated, IsAdminRole],
    )
    def void(self, request, pk=None):
        """Void a batch recorded by mistake (`production.services.void_batch`)."""
        batch = void_batch(
            request.tenant, request.user, self.get_object(), request.data.get("reason", "")
        )
        return Response(self.get_serializer(batch).data)


@extend_schema_view(
    list=extend_schema(
        tags=["Production"],
        parameters=[OpenApiParameter("batch", OpenApiTypes.UUID, required=False)],
    ),
    create=extend_schema(tags=["Production"]),
    retrieve=extend_schema(tags=["Production"]),
    destroy=extend_schema(tags=["Production"]),
)
class BatchMovementViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    """Exits (consumo interno, pérdida, donación, otro) and stock adjustments of
    a batch. Sales are `finance.Sale`. A movement is not edited: it is deleted
    and recorded again."""

    serializer_class = BatchMovementSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    http_method_names = ["get", "post", "delete", "head", "options"]
    queryset = BatchMovement.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        qs = BatchMovement.objects.for_tenant(tenant).filter(
            deleted_at__isnull=True, batch__deleted_at__isnull=True
        )
        qs = scope_to_permitted_facilities(qs, self.request.user, field="batch__facility")
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(batch__facility=facility)
        if self.request.query_params.get("batch"):
            qs = qs.filter(batch_id=self.request.query_params["batch"])
        return qs.select_related("batch")

    def perform_create(self, serializer):
        data = dict(serializer.validated_data)
        batch = data.pop("batch")
        allowed = scope_to_permitted_facilities(
            ProductionBatch.objects.filter(pk=batch.pk), self.request.user
        )
        if not allowed.exists():
            raise PermissionDenied("No tienes acceso a la sede de este lote.")
        serializer.instance = record_batch_movement(
            self.request.tenant, self.request.user, batch, data
        )

    def perform_destroy(self, instance):
        delete_batch_movement(self.request.tenant, self.request.user, instance)
