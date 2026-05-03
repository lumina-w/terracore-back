from rest_framework.routers import DefaultRouter

from .views import VaccineRecordViewSet

router = DefaultRouter()
router.register(r"vaccines", VaccineRecordViewSet, basename="vaccine-record")

urlpatterns = router.urls
