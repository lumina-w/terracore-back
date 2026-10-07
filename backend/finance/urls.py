from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    CropProfitabilityView,
    FinanceSummaryView,
    FinancialStatementViewSet,
    LossRecordViewSet,
    LoteCostViewSet,
    PurchaseViewSet,
    StatementRangeView,
    SupplierViewSet,
)

router = DefaultRouter()
router.register("statements", FinancialStatementViewSet, basename="financial-statement")
router.register("batch-costs", LoteCostViewSet, basename="batch-cost")
router.register("suppliers", SupplierViewSet, basename="supplier")
router.register("purchases", PurchaseViewSet, basename="purchase")
router.register("losses", LossRecordViewSet, basename="loss-record")

urlpatterns = [
    path("statements/range/", StatementRangeView.as_view(), name="statement-range"),
    path("summary/", FinanceSummaryView.as_view(), name="finance-summary"),
    path("crop-profitability/", CropProfitabilityView.as_view(), name="crop-profitability"),
    path("", include(router.urls)),
]
