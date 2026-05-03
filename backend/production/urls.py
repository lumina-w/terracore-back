from rest_framework.routers import DefaultRouter

from .views import ProductionBatchViewSet

router = DefaultRouter()
router.register(r"batches", ProductionBatchViewSet, basename="production-batch")

urlpatterns = router.urls
