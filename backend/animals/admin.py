from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin

from .models import Animal


@admin.register(Animal)
class AnimalAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "name", "type", "breed", "health_status", "tenant", "created_at")
    list_filter = ("type", "health_status")
    search_fields = ("code", "name", "tenant__name")
