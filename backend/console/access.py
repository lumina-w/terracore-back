from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.urls import reverse_lazy

OPS_CONSOLE_GROUP = "ops_console"


def has_console_access(user) -> bool:
    """Acceso al panel de operación: superusuario o miembro de ops_console.

    Deliberadamente NO acepta is_staff a secas: is_staff da acceso al admin de
    edición (/lw-console/), no al panel de consulta.
    """
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name=OPS_CONSOLE_GROUP).exists()


class OpsConsoleRequiredMixin(LoginRequiredMixin):
    """Exige sesión iniciada y acceso al panel de operación.

    Sin sesión: redirige al login. Con sesión pero sin permiso: 403 explícito.
    No depende de la lógica de permisos del admin de Django.
    """

    login_url = reverse_lazy("admin:login")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not has_console_access(request.user):
            raise PermissionDenied("No tienes acceso al panel de operación.")
        return super().dispatch(request, *args, **kwargs)
