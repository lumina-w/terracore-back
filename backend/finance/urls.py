from django.urls import path
from .views import FinanceSummaryView

urlpatterns = [
    path('resumen/', FinanceSummaryView.as_view(), name='finance-summary'),
]
