from django.contrib import admin


class ReadOnlyModelAdmin(admin.ModelAdmin):
    """Solo lectura en el admin.

    /lw-console/ es una consola de consulta, no de captura de datos: los
    registros operativos se crean y editan desde la API, donde pasan por los
    permisos de rol, el filtro de tenant y el log de auditoría. Registrarlos
    con CRUD completo daba a cualquier staff una vía para tocar datos de
    cualquier tenant saltándose todo eso.
    """

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
