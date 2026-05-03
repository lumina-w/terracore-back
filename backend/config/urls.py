from django.urls import path, include
from .api_router import router

urlpatterns = [
    path('api/v1/auth/', include('accounts.urls')),
    path('api/v1/dashboard/', include('dashboard.urls')),
    path('api/v1/', include(router.urls)),
]
