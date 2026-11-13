from rest_framework.routers import DefaultRouter

from animals.views import AnimalViewSet
from crops.views import CropViewSet
from health.views import VaccineRecordViewSet
from inventory.views import StockMovementViewSet, SupplyViewSet, ToolViewSet
from production.views import BatchMovementViewSet, ProductionBatchViewSet

router = DefaultRouter()
router.register("animals", AnimalViewSet, basename="animal")
router.register("crops", CropViewSet, basename="crop")
router.register("inventory/supplies", SupplyViewSet, basename="supply")
router.register("inventory/tools", ToolViewSet, basename="tool")
router.register("inventory/movements", StockMovementViewSet, basename="stock-movement")
router.register("production/batches", ProductionBatchViewSet, basename="production-batch")
router.register("production/movements", BatchMovementViewSet, basename="batch-movement")
router.register("health/vaccines", VaccineRecordViewSet, basename="vaccine-record")

# `salud-animal/vacunas`, `salud-animal/vacunaciones` and `salud-animal/dosis`
# (VacunaViewSet / RegistroVacunacionViewSet / DosisVacunacionViewSet) used to be
# registered here. Vaccination in the product runs entirely on VaccineRecord
# (`health/vaccines`); no frontend screen ever called these three, so they were
# public API that nothing consumed. Unregistering them is reversible and touches
# no data: the models and their tables are untouched.
#
# TODO: dropping the Vacuna / RegistroVacunacion / DosisVacunacion models and
# their tables is a separate decision that cannot be made from this repo. It
# needs a row count from production (`SELECT count(*)` on the VPS) to tell an
# unused subsystem apart from one that already holds customer data.
