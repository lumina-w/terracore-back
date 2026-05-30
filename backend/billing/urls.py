from django.urls import path
from .views import TenantStatusView, ActivateLicenseView

urlpatterns = [
    path('estado/',   TenantStatusView.as_view(),   name='tenant-status'),
    path('activar/',  ActivateLicenseView.as_view(), name='activate-license'),
]
