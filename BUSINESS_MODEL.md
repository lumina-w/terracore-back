# BUSINESS_MODEL.md — Modelo de Negocio TerraCore

## Planes

| Plan | Activación | Trial |
|---|---|---|
| Semilla | Default; sin código de licencia | 30 días desde registro |
| Profesional | Requiere `LicenseCode` con `plan='profesional'` | No |
| Enterprise | Requiere `LicenseCode` con `plan='enterprise'` | No |

`Tenant.plan` ∈ `['semilla', 'profesional', 'enterprise']`. `Tenant.trial_ends_at` — presente en trial; `null` con licencia activa.

**Estado del plan — `GET /api/v1/billing/status/`:**

```json
{
  "plan": "semilla",
  "is_trial": true,
  "trial_ends_at": "2026-06-06T...",
  "trial_expired": false,
  "days_remaining": 29,
  "active": true
}
```

---

## Diferenciación por Plan

El backend no implementa restricciones por plan en endpoints operativos — todos los módulos (animals, inventory, production, health, dashboard) funcionan igual para los tres planes actualmente.

La diferenciación de plan está preparada en la capa de datos (`Tenant.plan`) pero la lógica de gate por plan **aún no está implementada** en ningún ViewSet ni endpoint.

---

## Códigos de Licencia

- Generados desde Django Admin (`/lw-console/`) → `LicenseCodeAdmin` → acciones por plan
- Formato: `secrets.token_urlsafe(18).upper()[:24]`
- Un código solo puede usarse una vez (`is_used=True` al activar)
- Al activar: `Tenant.plan` se actualiza y `Tenant.trial_ends_at` se pone a `null`
- Al registrar sin código: `Tenant.plan = 'semilla'` + `Tenant.trial_ends_at = now() + 30 días`

---

## SLA

| Plan | Tipo | Tiempo de respuesta | Disponibilidad | Penalidades |
|---|---|---|---|---|
| Semilla | Best effort | Sin garantía | Sin garantía | No aplica |
| Profesional | Best effort | Sin garantía | Sin garantía | No aplica |
| Enterprise | Contractual | ≤ 2 h | 99.9 % mensual | Definidas en contrato |

SLA Enterprise se formaliza en contrato bilateral — no se implementa lógica de SLA en el sistema.

---

## Waitlist

`POST /api/v1/waitlist/` — captura email y lo agrega a lista Brevo. Variables requeridas: `BREVO_API_KEY`, `BREVO_LIST_ID`.

---

## Features Premium Planificados (no implementados)

- Dashboard diferenciado por plan (analítica Profesional, multifinca Enterprise)
- Trazabilidad completa GlobalG.A.P. (Enterprise)
- API externa con API key + rate limiting (Enterprise)
- Importación masiva Excel/CSV (todos los planes)
