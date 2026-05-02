from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/v1/auth/', include('accounts.urls')),
    path('api/v1/', include('animals.urls')),
    path('api/v1/inventory/', include('inventory.urls')),
    path('api/v1/production/', include('production.urls')),
    path('api/v1/health/', include('health.urls')),
    path('api/v1/dashboard/', include('dashboard.urls')),
]
