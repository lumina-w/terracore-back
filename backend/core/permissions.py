from rest_framework.permissions import BasePermission, SAFE_METHODS


class IsAdminRole(BasePermission):
    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) == 'admin'


class IsOperatorOrAbove(BasePermission):
    def has_permission(self, request, view):
        return (
            getattr(request.user, 'role', None) in ('admin', 'operator')
            and request.method != 'DELETE'
        )


class IsReadOnlyOrAbove(BasePermission):
    def has_permission(self, request, view):
        return request.method in SAFE_METHODS
