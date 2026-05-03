from rest_framework.routers import DefaultRouter

from .views import SupplyViewSet, ToolViewSet

router = DefaultRouter()
router.register(r"supplies", SupplyViewSet, basename="supply")
router.register(r"tools", ToolViewSet, basename="tool")

urlpatterns = router.urls
