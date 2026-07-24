from django.urls import path

from .views import (
    ExportApproveView,
    ExportCheckView,
    ExportConsumeView,
    ExportRejectView,
    ExportRequestView,
)

urlpatterns = [
    path('request/',         ExportRequestView.as_view(),  name='export-request'),
    path('check/',           ExportCheckView.as_view(),    name='export-check'),
    path('<uuid:pk>/approve/', ExportApproveView.as_view(), name='export-approve'),
    path('<uuid:pk>/reject/',  ExportRejectView.as_view(),  name='export-reject'),
    path('<uuid:pk>/consume/', ExportConsumeView.as_view(), name='export-consume'),
]
