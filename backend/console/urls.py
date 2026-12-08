from django.urls import path

from console.views import TenantDetailView, TenantListView

app_name = "console"

urlpatterns = [
    path("", TenantListView.as_view(), name="tenant-list"),
    path("tenants/<uuid:pk>/", TenantDetailView.as_view(), name="tenant-detail"),
]
