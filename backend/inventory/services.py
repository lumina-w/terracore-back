from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework.exceptions import ErrorDetail, PermissionDenied, ValidationError

from core.audit import log_action
from facilities.services import resolve_facility, scope_to_permitted_facilities

from .models import StockMovement, Supply, Tool, ToolMaintenance

# Un operario solo corrige (edita, borra o invierte) sus propios movimientos y
# solo durante esta ventana. El admin no tiene límite.
MOVEMENT_EDIT_WINDOW = timedelta(minutes=10)

# Lo que ve el cliente cuando una fila de un `import/` falla por un error
# inesperado (insumos, herramientas y lotes de producción). El texto de la
# excepción puede nombrar tablas, columnas o valores internos: se queda en el log.
IMPORT_ROW_ERROR = "No se pudo importar esta fila. Revisa sus datos e inténtalo de nuevo."

VALID_SUPPLY_ORDER_FIELDS = {
    "name",
    "-name",
    "category",
    "-category",
    "quantity",
    "-quantity",
    "min_quantity",
    "-min_quantity",
    "unit_cost",
    "-unit_cost",
    "last_purchase",
    "-last_purchase",
    "supplier",
    "-supplier",
}


def get_supply_queryset(tenant, params, user=None):
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)

    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    # legacy filter
    if params.get("low_stock") == "true":
        qs = qs.filter(Supply.low_stock_q())

    if name := params.get("name"):
        qs = qs.filter(name__icontains=name)

    if category := params.get("category"):
        qs = qs.filter(category=category)

    # Los tres estados reparten todo insumo en uno solo: `critico` sin stock,
    # `bajo` con stock pero debajo del mínimo (el mismo criterio que
    # `is_low_stock`) y `ok` el resto. Un insumo justo en su mínimo es `ok`.
    status = params.get("status")
    if status == "ok":
        qs = qs.filter(~Supply.low_stock_q(), quantity__gt=0)
    elif status == "bajo":
        qs = qs.filter(Supply.low_stock_q(), quantity__gt=0)
    elif status == "critico":
        qs = qs.filter(quantity=0)

    if v := params.get("quantity_min"):
        qs = qs.filter(quantity__gte=v)
    if v := params.get("quantity_max"):
        qs = qs.filter(quantity__lte=v)

    if v := params.get("min_quantity_min"):
        qs = qs.filter(min_quantity__gte=v)
    if v := params.get("min_quantity_max"):
        qs = qs.filter(min_quantity__lte=v)

    if supplier := params.get("supplier"):
        qs = qs.filter(supplier__icontains=supplier)

    if v := params.get("last_purchase_after"):
        qs = qs.filter(last_purchase__gte=v)
    if v := params.get("last_purchase_before"):
        qs = qs.filter(last_purchase__lte=v)

    if v := params.get("cost_min"):
        qs = qs.filter(unit_cost__gte=v)
    if v := params.get("cost_max"):
        qs = qs.filter(unit_cost__lte=v)

    ordering = params.get("ordering")
    if ordering and ordering in VALID_SUPPLY_ORDER_FIELDS:
        qs = qs.order_by(ordering)

    return qs


def create_supply(serializer, tenant, user):
    """Guarda un insumo nuevo y registra su stock inicial como movimiento.

    La cantidad solo se fija al crear; después cambia únicamente por
    `adjust-stock`/`decrease-stock`, que dejan su `StockMovement`. Así el stock
    inicial también queda en el historial, en la misma transacción que el alta:
    si el movimiento falla, el insumo no se crea a medias.
    """
    with transaction.atomic():
        instance = serializer.save(tenant=tenant)
        if instance.quantity > 0:
            StockMovement.objects.create(
                tenant=tenant,
                supply=instance,
                user=user,
                tipo=StockMovement.Tipo.ENTRADA,
                cantidad=instance.quantity,
                cantidad_anterior=0,
                cantidad_nueva=instance.quantity,
                reason=StockMovement.StockReason.INVENTARIO_INICIAL,
                # Lo pagado por el stock inicial: gasto de insumos en este momento.
                unit_cost=instance.unit_cost,
            )
    return instance


def get_supply_stats(tenant, user=None, params=None):
    qs = Supply.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)
    if params is not None:
        facility = resolve_facility(tenant, params)
        if facility is not None:
            qs = qs.filter(facility=facility)
    rows = qs.values("category").annotate(total=Sum("quantity")).order_by("category")
    categories = [r["category"] for r in rows]
    data = [float(r["total"]) for r in rows]
    return {"categories": categories, "data": data}


def get_tool_queryset(tenant, params=None, user=None):
    qs = Tool.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)
    if params is not None:
        facility = resolve_facility(tenant, params)
        if facility is not None:
            qs = qs.filter(facility=facility)
    return qs


def get_stock_movement_queryset(tenant, params=None, user=None):
    """Movimientos del tenant, recortados por sede a través del insumo.

    El movimiento no guarda sede: la hereda del insumo que mueve, así que tanto
    el permiso del usuario como `?facility=` se aplican sobre `supply__facility`.
    Los movimientos de un insumo borrado quedan fuera, igual que el insumo.
    """
    qs = scope_to_permitted_facilities(
        StockMovement.objects.filter(tenant=tenant, supply__deleted_at__isnull=True)
        .select_related("user", "supply", "reversed_by")
        .order_by("-created_at"),
        user,
        field="supply__facility",
    )
    if params is not None:
        facility = resolve_facility(tenant, params)
        if facility is not None:
            qs = qs.filter(supply__facility=facility)
    return qs


def check_can_modify_movement(user, movement, now=None):
    """Un operario solo corrige sus propios movimientos, y solo durante
    `MOVEMENT_EDIT_WINDOW`. Aplica a editar, borrar e invertir."""
    if getattr(user, "role", None) == "admin":
        return
    if movement.user_id is None or movement.user_id != user.pk:
        raise PermissionDenied("Solo quien registró el movimiento puede modificarlo.")
    now = now or timezone.now()
    if now - movement.created_at > MOVEMENT_EDIT_WINDOW:
        raise PermissionDenied("Ventana de edición cerrada")


def validate_movement_update(data):
    """Valida el body de un `PATCH` de movimiento antes de aplicar nada.

    - `reason`: una de `StockMovement.StockReason`. Es la misma lista que llena
      el modelo en todos los caminos que crean un movimiento (insumo nuevo,
      ajuste, descuento, vacuna, lote, inversión), así que el PATCH no puede
      dejar un texto que ninguno de ellos produce. Una razón vacía tampoco vale:
      solo la tienen las filas anteriores al campo.
    - `nota`: un texto. Puede ir vacío (el modelo la admite en blanco y es la
      forma de borrarla), pero `null` violaba el NOT NULL de la columna (500) y
      un número o un objeto se guardaba convertido a texto.

    Los `choices` del modelo no cambian: `PATCH` no pasa por `full_clean`, y por
    eso las reglas se comprueban aquí. Un campo que no viene no se valida. Los
    errores salen por campo y juntos: `{"reason": "...", "nota": "..."}`.
    """
    errors = {}
    if "reason" in data and data["reason"] not in StockMovement.StockReason.values:
        opciones = ", ".join(StockMovement.StockReason.values)
        errors["reason"] = f"Razón inválida. Opciones: {opciones}."
    if "nota" in data and not isinstance(data["nota"], str):
        errors["nota"] = "La nota debe ser un texto."
    if errors:
        raise ValidationError(errors)


class InsufficientStockError(ValidationError):
    """Stock insuficiente con la forma del Caso 3 del contrato de errores:
    `{"detail": "...", "available": 5.0, "requested": 10.0, "unit": "kg"}`.

    La clave raíz es `detail` y el contexto va al mismo nivel, con números.
    `ValidationError` convierte cada valor de un dict en texto ("5.0"), así que
    el dict se fija después del `__init__`. Antes se lanzaba con la clave
    `error`: el handler global la volvía `detail`, pero dejaba `available` y
    `requested` como errores de campo dentro de `errors`, y el cliente mostraba
    "5.0" en vez del mensaje.
    """

    def __init__(self, message, available, requested, unit):
        super().__init__(message)
        self.detail = {
            "detail": ErrorDetail(message, code="insufficient_stock"),
            "available": available,
            "requested": requested,
            "unit": unit,
        }


def decrease_supply_stock(tenant, supply, quantity, reason, user):
    """
    Decrease supply stock atomically. Must be called inside transaction.atomic().
    Raises InsufficientStockError (a ValidationError) if insufficient stock.
    Returns a dict with decrease info.
    """
    locked = Supply.objects.select_for_update().get(pk=supply.pk, tenant=tenant)

    # Decimal de punta a punta: 0.5 o 1.25 no acumulan error de coma flotante.
    quantity = Decimal(str(quantity))
    cantidad_anterior = locked.quantity
    cantidad_nueva = cantidad_anterior - quantity

    if cantidad_nueva < 0:
        raise InsufficientStockError(
            (
                f"Stock insuficiente para descontar {float(quantity)} {locked.unit} de "
                f"'{locked.name}'. Disponible: {float(cantidad_anterior)} {locked.unit}."
            ),
            available=float(cantidad_anterior),
            requested=float(quantity),
            unit=locked.unit,
        )

    locked.quantity = cantidad_nueva
    # `updated_at` para que el pull de /sync/ entregue el stock nuevo a los
    # demás dispositivos (filtra por `updated_at`). `version` no: el consumo es
    # consecuencia de crear otro registro, no una edición del insumo, y también
    # corre dentro del push, que ya fija la versión de lo que recibe.
    locked.save(update_fields=["quantity", "updated_at"])
    log_action(user, "UPDATE", "Supply", locked.pk)

    return {
        "supply_id": str(locked.id),
        "supply_name": locked.name,
        "quantity_decreased": float(quantity),
        "remaining": float(locked.quantity),
    }


def refresh_tool_summary(tool):
    """Point the tool's last maintenance and its cost at its latest live maintenance.

    The version goes up too, so a device holding the tool offline pulls the new
    summary instead of keeping the old one.
    """
    latest = (
        ToolMaintenance.objects.filter(tool=tool, deleted_at__isnull=True)
        .order_by("-date", "-created_at")
        .first()
    )
    Tool.objects.filter(pk=tool.pk).update(
        last_maintenance=latest.date if latest else None,
        maintenance_cost=latest.cost if latest else None,
        version=F("version") + 1,
        updated_at=timezone.now(),
    )


def record_tool_maintenance_from_tool(tool, user=None):
    """Keep the history in step with what the tool form saved.

    A new tool's last maintenance becomes the first row of its history. On an
    edit, a changed date or cost corrects the latest row (the form shows the
    latest one); a new maintenance is registered through its own endpoint.
    """
    if tool.last_maintenance is None:
        return
    cost = tool.maintenance_cost or Decimal("0")
    latest = (
        ToolMaintenance.objects.filter(tool=tool, deleted_at__isnull=True)
        .order_by("-date", "-created_at")
        .first()
    )
    if latest is None:
        ToolMaintenance.objects.create(
            tenant_id=tool.tenant_id,
            tool=tool,
            date=tool.last_maintenance,
            cost=cost,
            created_by=user if getattr(user, "is_authenticated", False) else None,
        )
    elif latest.date != tool.last_maintenance or latest.cost != cost:
        latest.date = tool.last_maintenance
        latest.cost = cost
        latest.version = F("version") + 1
        latest.save(update_fields=["date", "cost", "version", "updated_at"])
