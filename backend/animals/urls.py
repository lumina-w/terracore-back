from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import AnimalViewSet, AnimalHealthView, BulkDeleteAnimalView

router = DefaultRouter()
router.register(r"animals", AnimalViewSet, basename="animal")

urlpatterns = router.urls + [
    path("animals/<uuid:pk>/health/", AnimalHealthView.as_view(), name="animal-health"),
    path("animals/bulk-delete/", BulkDeleteAnimalView.as_view(), name="bulk-delete-animal"),
]
