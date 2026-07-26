from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    FinanceSummaryView,
    FinancialStatementViewSet,
    LossRecordViewSet,
    LoteCostViewSet,
    PurchaseViewSet,
    SupplierViewSet,
)

router = DefaultRouter()
router.register("statements", FinancialStatementViewSet, basename="financial-statement")
router.register("batch-costs", LoteCostViewSet, basename="batch-cost")
router.register("suppliers", SupplierViewSet, basename="supplier")
router.register("purchases", PurchaseViewSet, basename="purchase")
router.register("losses", LossRecordViewSet, basename="loss-record")

urlpatterns = [
    path("summary/", FinanceSummaryView.as_view(), name="finance-summary"),
    path("", include(router.urls)),
]
