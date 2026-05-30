from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import AnimalViewSet, AnimalHealthView, BulkDeleteAnimalView

router = DefaultRouter()
router.register(r"animales", AnimalViewSet, basename="animal")

urlpatterns = router.urls + [
    path("animales/<uuid:pk>/health/", AnimalHealthView.as_view(), name="animal-health"),
    path("animales/eliminacion-masiva/", BulkDeleteAnimalView.as_view(), name="bulk-delete-animal"),
]
