from datetime import date
from decimal import Decimal
from core.permissions import IsEnterprise
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from animals.models import Animal
from inventory.models import Supply, Tool
from production.models import ProductionBatch
from health.models import VaccineRecord


class FinanceSummaryView(APIView):
    permission_classes = [IsAuthenticated, IsEnterprise]

    def get(self, request):
        tenant = request.tenant
        today = date.today()
        month_start = today.replace(day=1)

        # Ingresos: lotes del mes con precio de venta
        batches_month = ProductionBatch.objects.filter(
            tenant=tenant,
            date__gte=month_start.isoformat(),
        )
        ingresos = sum(
            (b.quantity or 0) * (b.sale_price or 0)
            for b in batches_month
            if b.sale_price
        )
        ingresos_detalle = {}
        for b in batches_month:
            if b.sale_price:
                t = b.product_type
                ingresos_detalle[t] = ingresos_detalle.get(
                    t, Decimal('0')
                ) + ((b.quantity or 0) * b.sale_price)

        # Gastos salud: vacunaciones del mes con costo
        vaccines_month = VaccineRecord.objects.filter(
            tenant=tenant,
            applied_at__gte=month_start.isoformat(),
        )
        gastos_salud = sum(
            v.treatment_cost or 0
            for v in vaccines_month
            if v.treatment_cost
        )

        # Valor inventario insumos
        supplies = Supply.objects.filter(tenant=tenant)
        valor_inventario = sum(
            (s.quantity or 0) * (s.unit_cost or 0)
            for s in supplies
            if s.unit_cost
        )

        # Valor herramientas
        tools = Tool.objects.filter(tenant=tenant)
        valor_herramientas = sum(
            t.purchase_cost or 0
            for t in tools
            if t.purchase_cost
        )

        # Valor del hato
        animals = Animal.objects.filter(tenant=tenant)
        valor_hato = sum(
            a.purchase_price or 0
            for a in animals
            if a.purchase_price
        )

        utilidad = float(ingresos) - float(gastos_salud)

        return Response({
            'mes':                today.strftime('%B %Y'),
            'ingresos_mes':       float(ingresos),
            'ingresos_detalle':   {k: float(v) for k, v in ingresos_detalle.items()},
            'gastos_salud_mes':   float(gastos_salud),
            'utilidad_estimada':  utilidad,
            'valor_inventario':   float(valor_inventario),
            'valor_herramientas': float(valor_herramientas),
            'valor_hato':         float(valor_hato),
        })
