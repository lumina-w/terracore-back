from django.urls import include, path
from rest_framework.routers import DefaultRouter

from finance.views import (
    AnimalProfitabilityView,
    CropProfitabilityView,
    ExpenseViewSet,
    FinanceSummaryView,
    FinancialStatementViewSet,
    LossRecordViewSet,
    LoteCostViewSet,
    PaymentViewSet,
    PurchaseViewSet,
    SaleViewSet,
    StatementRangeView,
    SummaryDetailView,
    SupplierViewSet,
    WorkerViewSet,
    WorkLogViewSet,
)

router = DefaultRouter()
router.register("statements", FinancialStatementViewSet, basename="financial-statement")
router.register("batch-costs", LoteCostViewSet, basename="batch-cost")
router.register("suppliers", SupplierViewSet, basename="supplier")
router.register("purchases", PurchaseViewSet, basename="purchase")
router.register("losses", LossRecordViewSet, basename="loss-record")
router.register("workers", WorkerViewSet, basename="worker")
router.register("expenses", ExpenseViewSet, basename="expense")
router.register("work-logs", WorkLogViewSet, basename="work-log")
router.register("sales", SaleViewSet, basename="sale")
router.register("payments", PaymentViewSet, basename="payment")

urlpatterns = [
    path("statements/range/", StatementRangeView.as_view(), name="statement-range"),
    path("summary/", FinanceSummaryView.as_view(), name="finance-summary"),
    path("summary/detail/", SummaryDetailView.as_view(), name="finance-summary-detail"),
    path("crop-profitability/", CropProfitabilityView.as_view(), name="crop-profitability"),
    path("animal-profitability/", AnimalProfitabilityView.as_view(), name="animal-profitability"),
    path("", include(router.urls)),
]
