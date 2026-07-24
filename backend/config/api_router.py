from rest_framework.routers import DefaultRouter

from animals.views import AnimalViewSet
from health.views import (
    DosisVacunacionViewSet,
    RegistroVacunacionViewSet,
    VaccineRecordViewSet,
    VacunaViewSet,
)
from inventory.views import StockMovementViewSet, SupplyViewSet, ToolViewSet
from production.views import ProductionBatchViewSet

router = DefaultRouter()
router.register("animals", AnimalViewSet, basename="animal")
router.register("inventory/supplies", SupplyViewSet, basename="supply")
router.register("inventory/tools", ToolViewSet, basename="tool")
router.register("inventory/movements", StockMovementViewSet, basename="stock-movement")
router.register(
    "production/batches", ProductionBatchViewSet, basename="production-batch"
)
router.register("health/vaccines", VaccineRecordViewSet, basename="vaccine-record")
router.register("salud-animal/vacunas", VacunaViewSet, basename="vacuna")
router.register("salud-animal/vacunaciones", RegistroVacunacionViewSet, basename="registro-vacunacion")
router.register("salud-animal/dosis", DosisVacunacionViewSet, basename="dosis-vacunacion")
