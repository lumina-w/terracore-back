from django.contrib import admin

from .models import (
    FinancialStatement,
    LossRecord,
    LoteCost,
    Purchase,
    PurchaseItem,
    Supplier,
)


class ReadOnlyModelAdmin(admin.ModelAdmin):
    """Solo lectura: derivados, no se editan a mano desde la consola."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FinancialStatement)
class FinancialStatementAdmin(ReadOnlyModelAdmin):
    list_display = (
        "tenant",
        "period_start",
        "period_end",
        "period_type",
        "plan_level",
        "revenue_total",
        "expenses_total",
        "net_profit",
    )
    list_filter = ("period_type", "plan_level", "is_closed")
    search_fields = ("tenant__name",)
    date_hierarchy = "period_start"


@admin.register(LoteCost)
class LoteCostAdmin(ReadOnlyModelAdmin):
    list_display = (
        "tenant",
        "batch",
        "total_cost",
        "revenue",
        "margin",
        "margin_pct",
        "is_over_budget",
    )
    list_filter = ("is_over_budget",)
    search_fields = ("tenant__name", "batch__batch_code")


@admin.register(LossRecord)
class LossRecordAdmin(admin.ModelAdmin):
    list_display = ("tenant", "cause", "estimated_value", "occurred_at", "recorded_by")
    list_filter = ("cause",)
    search_fields = ("tenant__name", "description")
    date_hierarchy = "occurred_at"


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ("tenant", "name", "nit", "phone", "email", "is_active")
    list_filter = ("is_active",)
    search_fields = ("tenant__name", "name", "nit")


class PurchaseItemInline(admin.TabularInline):
    model = PurchaseItem
    extra = 0


@admin.register(Purchase)
class PurchaseAdmin(admin.ModelAdmin):
    list_display = ("tenant", "supplier", "date", "invoice_number", "status", "total_amount")
    list_filter = ("status",)
    search_fields = ("tenant__name", "supplier__name", "invoice_number")
    date_hierarchy = "date"
    inlines = [PurchaseItemInline]


@admin.register(PurchaseItem)
class PurchaseItemAdmin(admin.ModelAdmin):
    list_display = ("tenant", "purchase", "supply", "description", "quantity", "unit_cost", "subtotal")
    search_fields = ("tenant__name", "description")
