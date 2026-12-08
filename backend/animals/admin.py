from django.contrib import admin

from animals.models import Animal
from core.admin_mixins import ReadOnlyModelAdmin


@admin.register(Animal)
class AnimalAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "name", "type", "breed", "health_status", "tenant", "created_at")
    list_filter = ("type", "health_status")
    search_fields = ("code", "name", "tenant__name")
