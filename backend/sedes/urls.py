from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import SedeViewSet, UserSedePermissionViewSet

router = DefaultRouter()
router.register("permissions", UserSedePermissionViewSet, basename="sede-permission")
router.register("", SedeViewSet, basename="sede")

urlpatterns = [
    path("", include(router.urls)),
]
