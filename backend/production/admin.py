from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin
from production.models import ProductionBatch


@admin.register(ProductionBatch)
class ProductionBatchAdmin(ReadOnlyModelAdmin):
    list_display = ("batch_code", "product_type", "quantity", "unit", "tenant", "date")
    list_filter = ("product_type",)
    search_fields = ("batch_code", "tenant__name")
    date_hierarchy = "date"
