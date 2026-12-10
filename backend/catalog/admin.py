"""Django Admin fallback for the product catalog (mikairo-back ADR 0016)."""

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from catalog.models import (
    CatalogChangeLog,
    CatalogFaq,
    CatalogFeature,
    CatalogPlan,
    CatalogPlanFeature,
    CatalogPlanPrice,
    ProductProfile,
)
from catalog.services.rebuild import schedule_catalog_rebuild


class _CatalogAuditAdmin(admin.ModelAdmin):
    resource_type = ""

    def _resource_code(self, obj: Any) -> str:
        return str(getattr(obj, "code", getattr(obj, "slug", obj.pk)))

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        super().save_model(request, obj, form, change)
        CatalogChangeLog.objects.create(
            actor_type=CatalogChangeLog.ActorType.ADMIN,
            actor_ref=str(request.user.pk),
            resource_type=self.resource_type,
            resource_code=self._resource_code(obj),
            action=(CatalogChangeLog.Action.UPDATE if change else CatalogChangeLog.Action.CREATE),
        )
        schedule_catalog_rebuild()

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        code = self._resource_code(obj)
        super().delete_model(request, obj)
        CatalogChangeLog.objects.create(
            actor_type=CatalogChangeLog.ActorType.ADMIN,
            actor_ref=str(request.user.pk),
            resource_type=self.resource_type,
            resource_code=code,
            action=CatalogChangeLog.Action.DELETE,
        )
        schedule_catalog_rebuild()


@admin.register(ProductProfile)
class ProductProfileAdmin(_CatalogAuditAdmin):
    resource_type = "product"
    list_display = ("slug", "availability", "support_email", "updated_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return not ProductProfile.objects.exists()

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(CatalogFeature)
class CatalogFeatureAdmin(_CatalogAuditAdmin):
    resource_type = "feature"
    list_display = ("code", "category", "status", "is_highlighted", "sort_order", "updated_at")
    list_filter = ("status", "category", "is_highlighted")
    search_fields = ("code", "category")
    ordering = ("sort_order", "code")


class CatalogPlanPriceInline(admin.TabularInline):
    model = CatalogPlanPrice
    extra = 1


class CatalogPlanFeatureInline(admin.TabularInline):
    model = CatalogPlanFeature
    extra = 1
    autocomplete_fields = ("feature",)


@admin.register(CatalogPlan)
class CatalogPlanAdmin(_CatalogAuditAdmin):
    resource_type = "plan"
    list_display = ("code", "status", "pricing_mode", "is_featured", "sort_order", "updated_at")
    list_filter = ("status", "pricing_mode", "is_featured")
    search_fields = ("code",)
    ordering = ("sort_order", "code")
    inlines = (CatalogPlanPriceInline, CatalogPlanFeatureInline)


@admin.register(CatalogFaq)
class CatalogFaqAdmin(_CatalogAuditAdmin):
    resource_type = "faq"
    list_display = ("code", "category", "is_published", "sort_order", "updated_at")
    list_filter = ("category", "is_published")
    search_fields = ("code",)
    ordering = ("sort_order", "code")


@admin.register(CatalogChangeLog)
class CatalogChangeLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "resource_type", "resource_code", "actor_type")
    list_filter = ("actor_type", "resource_type", "action")
    search_fields = ("resource_code", "actor_ref")
    readonly_fields = (
        "id",
        "actor_type",
        "actor_ref",
        "resource_type",
        "resource_code",
        "action",
        "request_id",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
