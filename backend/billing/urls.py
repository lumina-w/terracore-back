from django.urls import path
from .views import TenantStatusView, ActivateLicenseView

urlpatterns = [
    path('status/',   TenantStatusView.as_view(),   name='tenant-status'),
    path('activate/', ActivateLicenseView.as_view(), name='activate-license'),
]
