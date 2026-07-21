from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS, BasePermission


class ModuleNotAvailableError(PermissionDenied):
    default_detail = "Este módulo no está disponible en tu plan."
    default_code = "module_not_available"


class PlanBasedPermission(BasePermission):
    required_plan = None

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        plan = getattr(user, "plan", None)

        if self.required_plan == "semilla":
            authorized = plan in ("trial", "semilla", "profesional", "enterprise")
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


class TrialExpiredPermission(BasePermission):
    """DRF-level guard for endpoints that need fine-grained trial enforcement."""

    message = {
        "detail": "Tu trial ha expirado. Adquiere un plan para continuar.",
        "recommend_plan": "SEMILLA",
        "redirect": "https://terracoreapp.co/#precios",
    }

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        user = request.user
        if not user or not user.is_authenticated:
            return True
        return not (
            getattr(user, "is_trial_expired", False)
            and getattr(user, "subscription_status", "active") != "active"
        )
