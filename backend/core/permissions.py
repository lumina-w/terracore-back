from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS, BasePermission


class ModuleNotAvailableError(PermissionDenied):
    """403 de un módulo que el plan del tenant no incluye.

    El motivo va en `detail` y el contexto (`current_plan`, `required_plan`,
    `upgrade_url`) queda en `context`: el handler global lo pone al mismo nivel
    que `detail`, junto con `code` (docs/API.md, Caso 4). Antes viajaba como un
    `detail` de tipo dict, que el handler leía como errores de campo.
    """

    default_detail = "Módulo no disponible en tu plan"
    default_code = "module_not_available"

    def __init__(self, current_plan=None, required_plan=None):
        super().__init__()
        self.context = {
            "current_plan": current_plan,
            "required_plan": required_plan,
            "upgrade_url": "https://terracoreapp.co/#precios",
        }


class PlanBasedPermission(BasePermission):
    """Autoriza contra `Tenant.plan`, la única fuente del plan contratado.

    `Tenant.plan` no tiene valor `trial`: un trial de un plan pagado ya llega
    aquí como `profesional`/`enterprise` (se fija al registrarse o activar una
    licencia), y uno sin licencia queda en el default `semilla`. Que esté en
    periodo de prueba lo dicen `billing_status`/`trial_ends_at`, no `plan`.
    """

    required_plan = None

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        tenant = getattr(request, "tenant", None)
        plan = getattr(tenant, "plan", None)

        if self.required_plan == "semilla":
            authorized = plan in ("semilla", "profesional", "enterprise")
        elif self.required_plan == "profesional":
            authorized = plan in ("profesional", "enterprise")
        elif self.required_plan == "enterprise":
            authorized = plan == "enterprise"
        else:
            return True

        if not authorized:
            raise ModuleNotAvailableError(current_plan=plan, required_plan=self.required_plan)
        return True


class IsSemillaOrAbove(PlanBasedPermission):
    required_plan = "semilla"


class IsProfessionalOrEnterprise(PlanBasedPermission):
    required_plan = "profesional"


class IsEnterprise(PlanBasedPermission):
    required_plan = "enterprise"


class IsAdminRole(BasePermission):
    def has_permission(self, request, view):
        return getattr(request.user, "role", None) == "admin"


class IsOperatorOrAbove(BasePermission):
    def has_permission(self, request, view):
        return (
            getattr(request.user, "role", None) in ("admin", "operator")
            and request.method != "DELETE"
        )


class IsAdminOrOperator(BasePermission):
    """Admin and operator can use all HTTP methods. Time-window checks are done in the view."""

    def has_permission(self, request, view):
        return getattr(request.user, "role", None) in ("admin", "operator")


class IsSafeMethodOnly(BasePermission):
    def has_permission(self, request, view):
        return request.method in SAFE_METHODS
