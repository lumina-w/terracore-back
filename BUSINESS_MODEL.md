# BUSINESS_MODEL.md — Modelo de Negocio TerraCore

## Planes

| Característica | Semilla | Profesional | Enterprise |
|---|---|---|---|
| Sedes | 1 (branch nullable) | 1 (branch nullable) | Múltiples |
| Dashboard | 6 métricas base | Todo Semilla + analítica | Todo Profesional + multifinca + widgets |
| Dashboard multifinca | ❌ | ❌ | ✅ |
| Trazabilidad | Básica (timeline) | Básica (timeline) | Completa (trace GlobalG.A.P.) |
| Importación masiva | ✅ | ✅ | ✅ |
| API externa | ❌ | ❌ | ✅ |
| SLA | Best effort | Best effort | Contractual ≤2h / 99.9% |
| Soporte | Sin garantía | Sin garantía | Penalidades contractuales |

---

## Dashboard por Plan

### Semilla — métricas base

- Animales activos
- Animales registrados este mes
- Insumos con stock bajo
- Vacunas vencidas
- Próximos refuerzos de vacuna
- Ingresos estimados del mes

### Profesional — todo Semilla + analítica

Agrega sobre las métricas Semilla:

- Tendencia de producción mes a mes
- Comparativo este mes vs mes anterior (diff %)
- Costo por lote de producción
- Consumo de insumos por período

### Enterprise — todo Profesional + multifinca + widgets

Agrega sobre Profesional:

- Vista consolidada multifinca (endpoint `/dashboard/multifinca/`)
- Widgets configurables por usuario (`UserDashboardWidget`)

---

## Trazabilidad

| Nivel | Planes | Endpoint | Descripción |
|---|---|---|---|
| Básica | Semilla, Profesional, Enterprise | `/api/v1/animals/{id}/timeline/` | Registro cronológico: vacunas, movimientos, producción, cambios de estado |
| Completa | Solo Enterprise | `/api/v1/animals/{id}/trace/` | Cadena animal → producto final con fechas, responsables, lotes e insumos. Compatible con GlobalG.A.P. |

---

## Importación Masiva

Disponible en todos los planes. Permite cargar registros en bulk desde Excel/CSV.

- Fase 1: Animals, Supplies, Tools
- Flujo: subir → validar → crear en bulk → reporte (X creados, Y errores con detalle de fila y razón)
- Filas válidas se crean aunque haya errores en otras filas
- Plantillas descargables por módulo con columnas predefinidas
- Cada importación genera un registro `ImportLog`

---

## SLA

| Plan | Tipo | Tiempo de respuesta | Disponibilidad | Penalidades |
|---|---|---|---|---|
| Semilla | Best effort | Sin garantía | Sin garantía | No aplica |
| Profesional | Best effort | Sin garantía | Sin garantía | No aplica |
| Enterprise | Contractual | ≤ 2 h | 99.9 % mensual | Definidas en contrato |

SLA Enterprise se formaliza en contrato bilateral — no se implementa lógica de SLA en el sistema.

---

## API Externa

Solo Enterprise. Acceso programático a endpoints seleccionados.

- Autenticación por API key (`X-API-Key` header)
- Rate limiting por tenant Enterprise (`ENTERPRISE_API_RATE_LIMIT`, default 1000 req/día)
- Endpoints elegibles definidos en contrato — no acceso libre al sistema completo
- Alcance acordado por implementación

---

## Waitlist

Planes Profesional y Enterprise muestran badge "Próximamente". Email capturado vía `POST /api/v1/waitlist/` → agregado a lista Brevo.

Variables requeridas: `BREVO_API_KEY`, `BREVO_LIST_ID`.
