from animals.views import AnimalViewSet
from health.views import (
    DosisVacunacionViewSet,
    RegistroVacunacionViewSet,
    VacunaViewSet,
    VaccineRecordViewSet,
)
from inventory.views import StockMovementViewSet, SupplyViewSet, ToolViewSet
from production.views import ProductionBatchViewSet
from rest_framework.routers import DefaultRouter

router = DefaultRouter()
router.register("animales", AnimalViewSet, basename="animal")
router.register("inventario/insumos", SupplyViewSet, basename="supply")
router.register("inventario/herramientas", ToolViewSet, basename="tool")
router.register("inventario/movimientos", StockMovementViewSet, basename="stock-movement")
router.register("produccion/lotes", ProductionBatchViewSet, basename="production-batch")
router.register("salud/registros-vacunacion", VaccineRecordViewSet, basename="vaccine-record")
router.register("salud/vacunas", VacunaViewSet, basename="vaccine-type")
router.register("salud/historial-vacunacion", RegistroVacunacionViewSet, basename="vaccination-record")
router.register("salud/dosis", DosisVacunacionViewSet, basename="vaccination-dose")
