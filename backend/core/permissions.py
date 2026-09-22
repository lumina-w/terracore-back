from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS, BasePermission


class ModuleNotAvailableError(PermissionDenied):
    default_detail = "Este módulo no está disponible en tu plan."
    default_code = "module_not_available"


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
            raise ModuleNotAvailableError(
                detail={
                    "message": "Módulo no disponible en tu plan",
                    "current_plan": plan,
                    "required_plan": self.required_plan,
                    "upgrade_url": "https://terracoreapp.co/#precios",
                }
            )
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
