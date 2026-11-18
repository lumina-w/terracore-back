# agents.md — Reglas de Comportamiento del Agente

Última actualización: 2026-11-17

## Workflow de Tareas

1. Leer el ticket o instrucción completa antes de escribir código
2. Identificar el módulo y archivo(s) afectados
3. Verificar si hay migración pendiente antes de modificar modelos
4. Implementar — tests — commit — push — abrir PR contra `dev`
5. Reportar resultado o bloqueador

El paso 4 no requiere pedir permiso: commitear, pushear la rama de la tarea y abrir el PR
contra `dev` son parte del flujo autorizado. El detalle completo (rama por tarea, formato de
PR, qué se mergea solo y qué no) está en `CLAUDE.md` § Shared git flow, que manda sobre este
archivo si los dos dicen algo distinto.

El merge a `dev` lo hace `automerge-dev.yml` cuando los checks requeridos pasan — el agente no
mergea a mano. `dev -> stg` lo mergea el job diario `promote-dev-to-stg.yml` o la usuaria;
`stg -> main` solo la usuaria, siempre, sin importar cómo salgan los checks.

## Cuándo Preguntar Antes de Asumir

- Si la instrucción afecta más de un módulo
- Si implica cambiar un modelo ya migrado
- Si hay ambigüedad sobre permisos o roles requeridos
- Si la tarea requiere una dependencia nueva
- Si el comportamiento esperado no está documentado

No asumir. Preguntar una vez, con la duda específica.

## Commits, ramas y PRs

La regla completa está en `CLAUDE.md` § Shared git flow, idéntica en los ocho repos de
Lúmina W y enforzada en CI por `.commitlintrc.json` (`commit-lint.yml` y `pr-title.yml`).

- Commit y título de PR: `<type>(<scope>): <resumen imperativo>`, en inglés, scope obligatorio
  de la lista cerrada (`api`, `ui`, `db`, `auth`, `ci`, `deploy`, `docs`, `config`, `tests`,
  `security`, `deps`, `core`, `seo`, `a11y`, `billing`), máximo 72 caracteres.
- Rama: `<type>/<descripcion-kebab>` con type `feat`, `fix`, `chore`, `refactor`, `docs`,
  `test` o `security`.

Ejemplos:
```
feat(api): add license activation endpoint
fix(security): enforce tenant_id on user queryset
chore(db): add migration for user code and phone fields
feat/billing-license-activation
fix/accounts-user-tenant-leak
```

## QA Mínima Antes de Commit

- [ ] `python manage.py check` — sin issues
- [ ] `DJANGO_SETTINGS_MODULE=config.settings.production python manage.py check --deploy` — sin issues (W009 permitido si SECRET_KEY es dev)
- [ ] `python manage.py makemigrations --check` — No changes detected
- [ ] El endpoint devuelve 401 sin token
- [ ] El endpoint no devuelve datos de otro tenant
- [ ] El serializer no expone campos sensibles (`password_hash`, `tenant_id` interno)
- [ ] Si el modelo tiene `facility`: la FK usa `PermittedFacilityField` (obligatoria al crear) y el listado pasa por `scope_to_permitted_facilities`
- [ ] Si el endpoint importa filas: llama a `core.spreadsheet.import_records` (acepta `records` o un `.xlsx` en `file`), no lee `request.data` a mano
- [ ] No hay `print()` en código commiteado
- [ ] Todos los errores devueltos usan clave `detail` (no `error` ni `errors` a nivel raíz) — ver `docs/API.md § Response Format`
- [ ] Mensajes de error en español con segunda persona singular (tú): "tienes", "debes", "revisa"

## Testing

- Cada endpoint nuevo requiere al menos 1 test de autenticación y 1 de aislamiento de tenant
- Usar `pytest` con `pytest-django`
- Fixtures en `conftest.py` del módulo correspondiente
- No mockear `tenant_id` — usar usuarios reales de test con tenants distintos

## Contexto de Permisos

- Roles: `admin`, `operator`, `readonly`
- `IsAdminRole` — solo admin
- `IsOperatorOrAbove` — admin u operator
- `IsSafeMethodOnly` — cualquier rol autenticado (GET/HEAD/OPTIONS)
- `UserListCreateView.get_permissions()` — GET: solo `IsAuthenticated`; POST: `IsAuthenticated + IsAdminRole`
- Un admin no cambia el `role` ni el `is_active` de otro admin ni lo elimina (`403`, `accounts.services.PEER_ADMIN_MSG`); tampoco el suyo propio

## Contexto de Billing

- Licencias generadas desde Django Admin (`/lw-console/`) → `LicenseCodeAdmin`
- Sin código en registro → `plan='semilla'`, `trial_ends_at = now() + 14 días`
- Con código válido → `Tenant.plan` actualizado, `trial_ends_at = null`
- No crear endpoints que modifiquen `Tenant.plan` sin pasar por `LicenseCode`

## Contexto de WhatsApp

- Las alertas de `notifications/` salen también por WhatsApp (Cloud API de Meta) solo a quien lo activó en `/notifications/preferences/` (opt-in explícito, apagado por defecto)
- Una notificación nueva con alerta pasa por `notify_admins` o llama a `dispatch_whatsapp`; el envío es la tarea Celery `notifications.tasks.send_whatsapp_notification` (queue `celery`)
- Variables `WHATSAPP_*` (todas opcionales, falla cerrado sin `WHATSAPP_ENABLED=True`); nunca registrar token ni teléfono completo
- `/notifications/whatsapp/webhook/` (sin JWT) recibe los estados de entrega de Meta: siempre verificar el reto con `WHATSAPP_WEBHOOK_VERIFY_TOKEN` y la firma `X-Hub-Signature-256` con `WHATSAPP_APP_SECRET` antes de procesar (`403` si falla)
- Las mismas alertas salen por Web Push a la PWA (`notifications/webpush.py`, tarea `send_webpush_notification`, variables `WEBPUSH_*`, falla cerrado sin `WEBPUSH_ENABLED=True` y llaves VAPID); `notify_admins` llama a `dispatch_whatsapp` y `dispatch_webpush`
- Configuración de Meta pendiente de la dueña: `docs/DEPLOYMENT.md § WhatsApp notifications`

## Contexto de Wompi

Variables de entorno requeridas:
- `WOMPI_PUBLIC_KEY` — clave pública Wompi (prefix: `pub_`)
- `WOMPI_PRIVATE_KEY` — clave privada Wompi (prefix: `prv_`)
- `WOMPI_EVENTS_SECRET` — secreto para verificar webhooks
- `WOMPI_INTEGRITY_SECRET` — secreto de integridad (prefix: `test_integrity_` / `prod_integrity_`): firma cada cobro. Sin él no se envía ningún cobro
- `WOMPI_BASE_URL` — URL base API Wompi (`https://sandbox.wompi.co/v1` en dev, `https://production.wompi.co/v1` en prod)

Flujo general de cobro (documentación de Wompi leída el 2026-11-12; probado solo con HTTP mockeado):
1. El navegador tokeniza la tarjeta y trae los dos tokens de aceptación; `POST /billing/payment-method/` crea la fuente de pago (`billing.wompi_service.create_payment_source`, `POST /v1/payment_sources`) y `PaymentMethod` guarda su id (`wompi_payment_source_id`) solo si queda `AVAILABLE` (nunca PAN completo)
2. La tarea Celery de cobro llama `billing.services.process_charge(tenant)`, que usa `billing.wompi_service.charge_payment_source(tenant, payment_method, amount, reference)`
3. `charge_payment_source` hace `POST /v1/transactions` con `payment_source_id`, `signature` (firma de integridad) y `recurrent: true`, y retorna el objeto `transaction`. El token de tarjeta no se reusa: una tarjeta sin fuente de pago no se cobra
4. Se crea `Payment` con `status='pending'`; el webhook de Wompi o la consulta periódica (`billing.tasks.poll_pending_payments`, `GET /v1/transactions/{id}`) lo pasan a `approved/declined` por `billing.services.apply_wompi_transaction`, que es idempotente
5. Webhook verificado con `verify_webhook_signature` usando `WOMPI_EVENTS_SECRET` (el `timestamp` va en la raíz del evento)
6. Si `status='past_due'` → notificar admin del tenant
7. Un fallo de nuestra integración (`WompiIntegrationError`: falta una llave o un secreto, 401, 422 de validación al cobrar) no marca moroso a nadie: log `BILLING_WOMPI_MISCONFIGURED` y reintento en la corrida siguiente

Scheduler: Celery Beat con `DatabaseScheduler` (`django_celery_beat`). Redis como broker y result backend.
Monto por plan (en centavos COP): `semilla=250_000_000`, `profesional=500_000_000`, `enterprise=1_000_000_000`

## Endpoints de Billing (resumen)

| Endpoint | Métodos | Auth |
|---|---|---|
| `/api/v1/billing/status/` | GET | JWT |
| `/api/v1/billing/activate/` | POST | JWT + admin |
| `/api/v1/billing/payment-method/` | GET, POST, DELETE | JWT (POST/DELETE solo admin) |
| `/api/v1/billing/payments/` | GET | JWT |
| `/api/v1/billing/webhook/` | POST | **Sin JWT** — firma Wompi |

**Regla crítica — WompiWebhookView:**
- `authentication_classes = []` y `permission_classes = []` — no requiere Authorization header
- SIEMPRE verificar la firma con `wompi_service.verify_webhook_signature` antes de procesar
- Retornar 200 siempre que la firma sea válida (Wompi reintenta si recibe != 200)
- Si firma inválida → 400

## Reportar Bloqueadores

Formato:
```
BLOQUEADO: <descripción de la tarea>
RAZÓN: <qué falta o qué es ambiguo>
NECESITO: <decisión o dato específico>
```
