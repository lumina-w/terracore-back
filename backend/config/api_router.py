from rest_framework.routers import DefaultRouter

from animals.views import AnimalViewSet
from crops.views import CropViewSet
from health.views import VaccineRecordViewSet
from inventory.views import (
    StockMovementViewSet,
    SupplyViewSet,
    ToolMaintenanceViewSet,
    ToolViewSet,
)
from production.views import BatchMovementViewSet, ProductionBatchViewSet

router = DefaultRouter()
router.register("animals", AnimalViewSet, basename="animal")
router.register("crops", CropViewSet, basename="crop")
router.register("inventory/supplies", SupplyViewSet, basename="supply")
router.register("inventory/tools", ToolViewSet, basename="tool")
router.register("inventory/tool-maintenances", ToolMaintenanceViewSet, basename="tool-maintenance")
router.register("inventory/movements", StockMovementViewSet, basename="stock-movement")
router.register("production/batches", ProductionBatchViewSet, basename="production-batch")
router.register("production/movements", BatchMovementViewSet, basename="batch-movement")
router.register("health/vaccines", VaccineRecordViewSet, basename="vaccine-record")

# `salud-animal/vacunas`, `salud-animal/vacunaciones` and `salud-animal/dosis`
# used to be registered here. Vaccination in the product runs entirely on
# VaccineRecord (`health/vaccines`); no frontend screen ever called those three.
# Their viewsets, serializers, service filters, signal receivers and the two
# scheduled jobs that read them are gone: nothing in the code reads or writes
# that subsystem any more.
#
# TODO: only the Vacuna / RegistroVacunacion / DosisVacunacion models
# (`health/models.py`), their tables and their migrations remain, untouched.
# Dropping them is the owner's decision and cannot be made from this repo: it
# needs a row count from production (`SELECT count(*)` on the three tables, on
# the VPS) to tell an unused subsystem apart from one that holds customer data.
