from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import FacilityViewSet, UserFacilityPermissionViewSet

router = DefaultRouter()
router.register(
    "permissions", UserFacilityPermissionViewSet, basename="facility-permission"
)
router.register("", FacilityViewSet, basename="facility")

urlpatterns = [
    path("", include(router.urls)),
]
