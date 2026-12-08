from django.urls import include, path
from rest_framework.routers import DefaultRouter

from facilities.views import FacilityViewSet, LocationViewSet, UserFacilityPermissionViewSet

router = DefaultRouter()
router.register("locations", LocationViewSet, basename="facility-location")
router.register("permissions", UserFacilityPermissionViewSet, basename="facility-permission")
router.register("", FacilityViewSet, basename="facility")

urlpatterns = [
    path("", include(router.urls)),
]
