from rest_framework.routers import DefaultRouter

from animals.views import AnimalViewSet
from inventory.views import SupplyViewSet, ToolViewSet
from production.views import ProductionBatchViewSet
from health.views import VaccineRecordViewSet

router = DefaultRouter()
router.register('animals', AnimalViewSet, basename='animal')
router.register('inventory/supplies', SupplyViewSet, basename='supply')
router.register('inventory/tools', ToolViewSet, basename='tool')
router.register('production/batches', ProductionBatchViewSet, basename='production-batch')
router.register('health/vaccines', VaccineRecordViewSet, basename='vaccine-record')
