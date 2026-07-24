from rest_framework import serializers


class TenantScopedPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """
    PrimaryKeyRelatedField que solo resuelve objetos del tenant del request.

    Un PrimaryKeyRelatedField normal resuelve contra `Model.objects.all()`, así
    que el aislamiento entre tenants queda dependiendo de que alguien acuerde
    escribir el `validate_<campo>` correspondiente. Olvidarlo al añadir una FK
    abre un IDOR silencioso. Aquí el filtro es el comportamiento por defecto:
    un pk de otro tenant simplemente no existe.

    Falla cerrado: sin tenant en el request no resuelve nada.
    """

    def get_queryset(self):
        queryset = super().get_queryset()
        tenant = getattr(self.context.get("request"), "tenant", None)
        if tenant is None:
            return queryset.none()
        return queryset.filter(tenant=tenant)
