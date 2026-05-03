from django.contrib import admin
from django.urls import path, include
from .api_router import router

urlpatterns = [
    path('tc-internal-ops/', admin.site.urls),
    path('api/v1/auth/', include('accounts.urls')),
    path('api/v1/dashboard/', include('dashboard.urls')),
    path('api/v1/', include(router.urls)),
]
