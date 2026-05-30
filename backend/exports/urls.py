from django.urls import path

from .views import ExportApproveView, ExportCheckView, ExportConsumeView, ExportRejectView, ExportRequestView

urlpatterns = [
    path('solicitar/',           ExportRequestView.as_view(),  name='export-request'),
    path('verificar/',           ExportCheckView.as_view(),    name='export-check'),
    path('<uuid:pk>/aprobar/',   ExportApproveView.as_view(),  name='export-approve'),
    path('<uuid:pk>/rechazar/',  ExportRejectView.as_view(),   name='export-reject'),
    path('<uuid:pk>/consumir/',  ExportConsumeView.as_view(),  name='export-consume'),
]
