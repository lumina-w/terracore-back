from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsAdminRole(BasePermission):
    def has_permission(self, request, view):
        return getattr(request.user, "role", None) == "admin"


class IsOperatorOrAbove(BasePermission):
    def has_permission(self, request, view):
        return (
            getattr(request.user, "role", None) in ("admin", "operator")
            and request.method != "DELETE"
        )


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
