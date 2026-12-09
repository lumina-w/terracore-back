# CLAUDE.md — TerraCore Runtime Context

## Deploy

✅ Backend en producción: **https://terracoreapp.co** (Hostinger VPS, IP `77.37.49.224`)

Staging: **https://stg.terracoreapp.co**, en el mismo VPS. Su nginx publica `2053:443` y una Origin Rule de Cloudflare envía ese hostname a ese puerto (`docs/DEPLOYMENT.md § Staging behind Cloudflare`).

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.14, Django 6.0, Django REST Framework 3.18 |
| Base de datos | PostgreSQL 16 (Docker, sin puerto expuesto en prod) |
| Auth | JWT stateless (access + refresh token) — `djangorestframework-simplejwt` |
| Email | SMTP, relay de Brevo (`smtp-relay.brevo.com:587`) |
| OAuth | Google OAuth (access_token → tokeninfo: valida `aud` y `email_verified`) |
| Proxy | Nginx (SSL, rate limiting, restricción de red del admin) |
| Tareas asíncronas | Celery 5.6 con Redis 7 (broker y result backend) |
| Caché | Redis 7, el mismo de Celery en otra base de datos (`RedisCache` de Django): contadores de throttling comunes a todos los workers |
| Scheduler | Celery Beat (`django_celery_beat`, tareas de billing: las diarias y `poll_pending_payments` cada 10 min) + `django-apscheduler` (`manage.py runscheduler`) |
| Containers | Docker, Docker Compose |
| CI/CD | GitHub Actions (pytest + pip-audit; deploy from the `terracore-vps` runner on the VPS) |

## Multitenancy

Cada modelo operativo tiene `tenant_id` (FK → Tenant). El `tenant_id`
se extrae del JWT en cada request — nunca del body ni de la URL.
Todo queryset base filtra por `tenant_id` antes de responder.

## Tipo de operación

`Tenant.operation_type` (`ganadera` / `agricola` / `mixta`, default `mixta`) dice
qué produce el cliente y con eso qué módulos le corresponden: una operación
ganadera no ve Cultivos y una agrícola no ve Animales. Se lee en
`GET /api/v1/billing/status/` y solo un admin lo cambia con `PATCH` en esa misma
ruta.

Es una decisión de presentación, no un permiso: el backend no bloquea endpoints
por tipo de operación. Quien decide el acceso sigue siendo el plan y el rol.

## Plan

`Tenant.plan` (`semilla` / `profesional` / `enterprise`, default `semilla`) es la
única fuente del plan contratado. Todo el gating lo lee de ahí: `PlanBasedPermission`
(`core/permissions.py`), `tenant_plan_level()` (`finance/services.py`) y los topes de
usuarios, sedes y el rol Colaborador. `User` no guarda plan, y `/auth/users/me/` no lo
expone: el cliente lo lee en `GET /api/v1/billing/status/`.

Los topes de usuarios y sedes viven en `core/plan_limits.py` (Semilla 5/1, Profesional 10/5,
Enterprise sin tope); al superarlos la respuesta es `400` con `code: "plan_limit_reached"`,
`resource` y `next_plan`, y `GET /billing/status/` los publica en `limits` junto con
`tools_enabled`. El JWT dura 24 h (access) y 180 días (refresh con rotación y blacklist: cada refresh entrega uno nuevo de 180 días, sesión deslizante). The refresh token only travels as the HttpOnly cookie `tc_refresh` (`accounts/cookies.py`); a cookie-based `refresh/` or `logout/` needs the `X-TerraCore-Auth: 1` header (`docs/API.md § Refresh token cookie`).

No existe un plan `trial`. Un tenant en prueba se gatea por el plan que está probando;
que esté en prueba lo dicen `Tenant.trial_ends_at`/`billing_status`. Toda prueba tiene fecha
de fin: `Tenant.save` la abre (`core.models.TRIAL_DAYS`) y la restricción
`tenant_trial_has_end_date` rechaza `billing_status="trial"` con `trial_ends_at` nulo.
`FinancialStatement.PlanLevel` es otro concepto: la foto del nivel de detalle con que se
generó cada P&L.

## Cobros con Wompi

Hecho con la documentación de Wompi (docs.wompi.co, leída el 2026-11-12) y probado solo con HTTP
mockeado: nada de esto ha corrido aún contra el sandbox (lista de pendientes en
`docs/PRODUCTION_READINESS.md § 2`). Todo el HTTP vive en `billing/wompi_service.py`; qué se cobra
y qué le pasa al tenant, en `billing/services.py`.

- **Tarjeta = fuente de pago.** Un token de tarjeta no se puede reusar, así que
  `POST /billing/payment-method/` (`services.register_payment_method`) crea la fuente de pago
  (`POST /payment_sources`, con los dos tokens de aceptación que el pagador aceptó en pantalla) y
  solo guarda si queda `AVAILABLE` (`PaymentMethod.wompi_payment_source_id`). `PENDING` es 3-D
  Secure, que no está implementado para fuentes de pago: no se guarda. Reemplazar o quitar la
  tarjeta anula la fuente anterior sin bloquear si falla.
- **Cobro.** `process_charge` usa `wompi_service.charge_payment_source`: `payment_source_id`,
  `signature` (firma de integridad: SHA256 de referencia + monto + moneda +
  `WOMPI_INTEGRITY_SECRET`) y `recurrent: true`. No manda tokens de aceptación (por confirmar en
  sandbox). Una tarjeta sin fuente de pago (anterior al cambio) se trata como no tener tarjeta
  (`services.chargeable_payment_method`) y `GET /billing/status/` la reporta con
  `has_payment_method=false` y `payment_method_needs_update=true`.
- **Falla cerrado sin castigar al tenant.** `wompi_service.WompiIntegrationError` (falta
  `WOMPI_PRIVATE_KEY` o `WOMPI_INTEGRITY_SECRET`, Wompi responde 401, o 422
  `INPUT_VALIDATION_ERROR` a un cobro) no deja pago fallido ni moroso: log `CRITICAL` con
  `BILLING_WOMPI_MISCONFIGURED` y reintento en la corrida siguiente. Un camino nuevo que cobre
  respeta esa excepción.
- **Resultado.** Wompi crea toda transacción en `PENDING`. El estado final llega por el webhook
  (`verify_webhook_signature`: `timestamp` en la raíz del evento, ventana anti-replay de 300 s que
  rechaza los reintentos de Wompi) o por `billing.tasks.poll_pending_payments` (cada 10 min,
  `GET /transactions/{id}`). Los dos pasan por `services.apply_wompi_transaction`, que es
  idempotente: cualquier camino nuevo que traiga un resultado de Wompi pasa por ahí.
- Nunca registres en el log llaves, secretos, tokens de tarjeta ni tokens de aceptación. Los tests
  no hablan con Wompi: `conftest.py` cierra la red de `billing.wompi_service`.

Detalle en `docs/API.md § Billing` y `docs/DEPLOYMENT.md § Wompi payments`.

## Datos de pago y solo lectura

- **La tarjeta y los pagos son del admin.** `GET /billing/payment-method/` y
  `GET /billing/payments/` exigen `IsAdminRole`. `GET /billing/status/` lo lee todo rol (plan,
  topes y módulos salen de ahí), así que `TenantStatusView` le quita a quien no es admin solo
  `last_four`, `card_brand` y `recent_payments` (`null`, `null`, `[]`, con las claves presentes).
  Un campo nuevo de `status/` con datos de la tarjeta o de un pago sigue esa regla; uno que el
  cliente use para decidir menú, rutas o avisos va para todos los roles.
- **Solo lectura.** `TrialExpiredMiddleware` (`core/middleware.py`) rechaza las escrituras de una
  cuenta `past_due`, `cancelled` o con la prueba vencida sin tarjeta, salvo `EXEMPT_PATHS`. Una
  cuenta `past_due` o `cancelled` conserva además el flujo de exportación (`EXPORT_FLOW_ROUTES`:
  las cuatro escrituras de `exports/`, cada una con su método), para poder llevarse sus datos; la
  prueba vencida y el tenant inactivo no. La excepción solo salta el middleware: el plan (Semilla
  no exporta), el rol y la aprobación los siguen decidiendo las vistas de `exports/`. No la
  amplíes a otra ruta ni a otro estado sin decisión de producto. Tabla por estado en
  `docs/API.md § Exportar en solo lectura`.

## Código de referido

`Tenant.referral_code` identifica al vendedor que trajo al cliente (catálogo
`core.ReferralCode`), para pagarle comisión cuando el cliente paga. Se fija con
`billing.services.apply_referral_code` (normaliza, exige un código activo, set-once)
desde `POST /auth/register/`, `POST /auth/google/` (solo cuenta nueva) y
`POST /billing/referral/` (admin). No se pide al pagar: cada `Payment` copia el código
del tenant al crearse (`Payment.referral_code`). `GET /billing/status/` expone
`referral_code` y `referral_editable`, nunca el nombre del vendedor. Detalle en
`docs/API.md § Código de referido`.

## Sede obligatoria

Ningún módulo operativo crea registros sin sede: `facility` es obligatorio al **crear**
animales, cultivos, lotes, insumos, herramientas, compras y pérdidas, por REST, por importe
CSV y por el push de `/sync/`. Lo aplica `PermittedFacilityField` (`core/fields.py`): `400`
por campo (`errors.facility`, código `facility_required`, texto en
`facilities.services.FACILITY_REQUIRED_MSG`, que el handler y `/sync/` suben también a
`detail`). Es solo de escritura nueva: un registro anterior sin sede se lee y se edita sin
mandarla, y no hay migración; lo que se rechaza es crear sin sede y quitarle la sede a un
registro que ya la tiene. Los importes CSV aceptan `facility` en la raíz del cuerpo
(`facilities.services.apply_import_facility`) para no repetirla en cada fila. Las vacunas
(sede del animal) y los proveedores (sin sede) quedan fuera. Un modelo operativo nuevo con
`facility` usa `PermittedFacilityField` y hereda la regla. En los tests, `backend/conftest.py`
añade la sede del tenant a las altas, importes y registros nuevos de `/sync/` que no la traen
(como hace el cliente real); un test de la propia regla lo apaga con
`pytestmark = pytest.mark.no_default_facility`. Detalle en `docs/API.md § Sede obligatoria`.

## Alcance por sede en el pull de `/sync/`

`GET /sync/` (`sync.services.build_pull`) incluye `facility_scope`: `None` si el usuario no está
acotado, o la lista ordenada de sus sedes, posiblemente vacía (`sync.services.facility_scope`, que
es `permitted_facility_ids` en JSON). Un cambio de acceso (otorgar, retirar, borrar la sede, pasar
a admin o dejar de serlo) no toca ninguna fila, así que el pull incremental no lo delataba: el
dispositivo compara este valor con el de su último pull y, si cambió, pide todo de nuevo y quita lo
que ya no le corresponde. Se calcula antes que las filas, a propósito: si el alcance cambia a mitad
de la respuesta, lo anunciado es el anterior y el pull siguiente lo nota. Es solo informativo; lo que
se lee lo sigue decidiendo `scope_to_permitted_facilities`. Detalle en `docs/API.md § GET /sync/`.

## Correo de usuario

El correo se guarda en minúsculas completas (`UserManager.normalize_email`; Django solo baja
el dominio) y toda búsqueda por correo es insensible a mayúsculas (`User.objects.by_email`,
`get_by_natural_key` para el login, que prefiere la coincidencia exacta): las cuentas
anteriores, con mayúsculas en la parte local, siguen entrando sin migración. Una vista nueva
que busque un usuario por correo usa `by_email`, no `filter(email=...)`. `forgot-password/`
de una cuenta sin confirmar reenvía el código de confirmación. Detalle en `docs/API.md`.

## Perfil de usuario

`User.documento_tipo` (`CC` / `CE` / `PA` / `PPT` / `PEP` / `DIE`, vacío en usuarios anteriores) acompaña a `documento`;
el registro exige el tipo si viene el documento y valida el formato por tipo. `phone` se
escribe `+<indicativo> <número>` (`+57 3001234567`). Nombre, empresa, cargo y dirección
pasan por los validadores de `core/validators.py` (letras Unicode con tildes, ñ y la
puntuación de cada campo; sin símbolos de inyección). En `/me/` y usuarios solo se valida
lo que cambia, para no romper a los usuarios con datos anteriores. El NIT, opcional, lleva el dígito de
verificación de la DIAN (`core/validators.py::validate_nit`). La foto de perfil solo cambia por
`POST/DELETE /auth/users/me/avatar/` (`accounts/avatar.py`: 2 MB, tipo por contenido, recodificada a WEBP
sin metadatos, nombre aleatorio); en el resto de serializers `avatar` es de solo lectura. La verificación
opcional de identidad y NIT (`/auth/verification/`, `accounts/verification.py`, `VerificationRequest`) guarda
los documentos en `PRIVATE_MEDIA_ROOT` (volumen solo de `web`, nunca bajo `/media/`), el staff la revisa a
mano en `/lw-console/` y revisar borra los archivos. `farm_name` de `/me/` es vacío solo mientras `Tenant.name_is_provisional` (marca puesta por el
alta con Google, apagada al guardar un nombre real; el nombre en sí puede ser cualquiera). Invitar un usuario es atómico: si el correo no sale (invitar o reenviar acceso), `400` con
`invitation_email_failed` y no queda usuario ni token (timeout `INVITATION_EMAIL_TIMEOUT`, 5 s). `POST /auth/google/`
devuelve además `profile` (userinfo + teléfono best-effort de la People API). Detalle en
`docs/API.md`.

## Importaciones masivas (CSV y Excel)

Los `POST .../import/` (animals, crops, inventory supplies/tools, production, health) reciben
`{"records": [...]}` (el cliente lee el CSV en el navegador) o un `.xlsx` en el campo `file`
(`multipart/form-data`). `core/spreadsheet.py::import_records(request, serializer)` es el único
punto que convierte el libro en esa misma lista, y el endpoint la valida con sus reglas de
siempre: nada de validación de negocio en el parser. El encabezado usa los campos de la API.
El tipo se decide por contenido (solo ZIP OOXML; `.xls` y `.xlsm` se rechazan), con topes de
tamaño, descomprimido, filas y columnas, y `openpyxl` en `read_only` + `data_only` (no evalúa
fórmulas). Un endpoint de import nuevo llama a `import_records`, no lee `request.data` a mano.
Detalle en `docs/API.md § Importación desde Excel`.

## WhatsApp (Cloud API de Meta)

Las alertas de `notifications/` pueden salir también por WhatsApp. El cliente HTTP vive aislado
en `notifications/whatsapp.py` (normaliza a E.164, enmascara teléfonos, envía plantillas, nunca
registra token ni número completo), la lógica en `notifications/services.py`
(`dispatch_whatsapp`, `update_preferences`) y el envío en la tarea Celery
`notifications.tasks.send_whatsapp_notification` (reintentos con backoff solo en fallos
transitorios). Todo se configura por entorno (`WHATSAPP_*`) y falla cerrado. Las preferencias
son `NotificationPreference` (opt-in explícito, apagado por defecto, ligado al teléfono
autorizado) y se exponen en `/notifications/preferences/`. Una notificación nueva con alerta
debe pasar por `notify_admins` o llamar a `dispatch_whatsapp`. Los estados de entrega llegan por el
webhook público `/notifications/whatsapp/webhook/` (reto con `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, firma
`X-Hub-Signature-256` con `WHATSAPP_APP_SECRET`; sin ellos falla cerrado). Las mismas alertas salen
también por Web Push a la PWA instalada (`notifications/webpush.py`, `WebPushSubscription`, tarea
`send_webpush_notification`, `WEBPUSH_*`; `notify_admins` llama a `dispatch_webpush`). Detalle en
`docs/API.md` y `docs/DEPLOYMENT.md § WhatsApp notifications`.

**Destinatarios por sede.** `notify_admins`, `activity.emit` y `_notify_tenant_admins` exigen
`facility_id` (sin valor por defecto): la sede del registro del que habla el evento (`None` si no
tiene) o `TENANT_WIDE` si el evento no es de un registro con sede (usuarios, proveedores, accesos a
sedes, empresa, plan, pagos, resumen de importación o exportación CSV). Con sede, el evento y su
aviso por WhatsApp solo llegan a quien puede verla (`services.event_recipients`: el admin siempre;
el resto según `permitted_facility_ids`, y un registro sin sede no le llega a un usuario acotado),
la misma regla de los listados. En `signals.py` cada `Spec` declara `facility=` (`_own_facility`, la
ruta propia de la vacuna o de la sede, o `_tenant_wide`); un modelo nuevo tiene que elegir.

**Stock bajo: una alerta por cruce.** `stock_low` (`signals._supply_hook`) sale solo cuando el insumo
CRUZA a stock bajo: `pre_save` guarda la foto de la fila y el hook compara si ya estaba bajo
(`_was_low_stock`) con `Supply.is_low_stock` de lo que se guarda. Avisa si estaba en su mínimo o por
encima y queda debajo, si el mínimo sube por encima del stock, o si nace bajo; mientras siga bajo, el
guardado es un `supply_updated` normal. No hay columna nueva ni migración. Depende de que todo camino
que mueve el stock guarde el modelo (`save()`, también con `update_fields`): hoy lo hacen REST,
`adjust-stock`, `decrease-stock`, borrar e invertir movimientos, lotes, vacunas y `/sync/`. Un
`QuerySet.update()` o un `F()` sobre `quantity` o `min_quantity` no dispara señales y se saltaría la
alerta: no lo uses para mover stock. La alerta diaria `stock_critico` (08:00) es el recordatorio
periódico y no cambia. Una alerta se emite con `emit(..., alert=True)`: dentro de un
`activity_batch` espera a que el lote termine (un registro deshecho no deja la suya) pero no se
resume ni se cuenta, sale una por registro.

## Caché compartida y throttling

`CACHES["default"]` (`config/settings/base.py`) es Redis con el backend de Django
(`django.core.cache.backends.redis.RedisCache`, sin `django-redis`). Ahí viven los contadores de
`ScopedRateThrottle` (including auth, billing, import, export, sync, bulk and report scopes) y el de
reenvíos por correo de `ResendConfirmationView`: son uno solo para los workers de gunicorn y
sobreviven a un deploy. Antes no había `CACHES`, Django usaba una caché por proceso y cada worker
contaba por su lado.

- **URL**: `CACHE_URL` es opcional. Sin ella, `config/cache.py::default_cache_url` toma
  `CELERY_BROKER_URL` (mismo host y credenciales) y le pone la primera base de datos, desde la 1,
  que no usan ni el broker ni `CELERY_RESULT_BACKEND`: la **1** con la configuración de los
  servidores (Celery en la 0). Con un broker que no es `redis://` o `rediss://` hay que definir
  `CACHE_URL`: `production.py` y `staging.py` no cargan sin ella (`require_shared_cache`);
  `base.py` no lanza al importarse, porque también lo cargan los tests y CI.
- **JSON, no pickle**: el backend de Django guarda con pickle, y leer un pickle ejecuta lo que
  traiga. `OPTIONS["serializer"]` es `config.cache.JSONCacheSerializer`: quien pudiera escribir en
  ese Redis (sin contraseña en la red interna de compose) no ejecuta código en `web`. Un valor que
  no sea JSON falla al guardarlo.
- **Nunca en la base del broker**: `cache.clear()` es un `FLUSHDB` de la base de la caché (no
  respeta `KEY_PREFIX`) y en la 0 borraría las tareas encoladas. Ningún código fuera de los tests
  lo llama.
- **`KEY_PREFIX`** por entorno: `terracore-prod` (`production.py`) y `terracore-stg`
  (`staging.py`). Cada stack tiene su propio Redis; el prefijo evita que compartan contadores si
  algún día comparten uno.
- **Sin Redis**: `test.py` (y `ci.py`) usan `LocMemCache` siempre, y `local.py` también salvo
  que se defina `CACHE_URL`.
- **Redis caído**: un endpoint con `throttle_scope` responde `500` con el contrato de errores
  (`detail`, sin traza; the log records the exception type without its message) y la vista no se ejecuta:
  falla cerrado. Tarda como mucho los timeouts de `OPTIONS` (2 s de conexión, 2 s de lectura) y se
  recupera solo cuando Redis vuelve. Endpoints without `throttle_scope`, including
  `/health/` and `refresh`, do not access the cache.

Un uso nuevo de `django.core.cache` queda en Redis y hace que su endpoint dependa de él: no lo
metas en un endpoint de negocio sin decidir qué pasa cuando Redis no responde. Detalle en
`docs/DEPLOYMENT.md § Shared cache (throttle counters)`.

## Costos obligatorios al crear

Todo módulo operativo exige su costo al **crear** (REST, importe CSV/Excel y push de `/sync/`), con
el mismo enfoque que la sede obligatoria: `core/fields.py::RequiredOnCreateCostField` (y
`RequiredOnCreateDateField`) en el serializer; vacío, `null` o ausente es `400` por campo
(`errors.<campo>`, código `required`) y `0` vale ("sin costo"). Solo escritura nueva: las columnas
siguen nullable, no hay migración de datos y un registro anterior con `null` se edita sin mandarlo
(quitarle un costo que ya tiene se rechaza). Campos: cultivos `planting_cost` y `maintenance_cost`;
animales `purchase_price` y `acquired_at`; insumos `unit_cost`; herramientas `purchase_cost` y
`maintenance_cost`; salud `treatment_cost`; producción `cost` y `sale_price`. Un campo de costo nuevo
usa esa clase. En los tests, `backend/conftest.py` añade `0` (o la fecha de hoy) a las altas, importes
y registros nuevos de `/sync/` que no lo traen (también los obligatorios de sedes, usuarios y eventos de
salud; el usuario que publica un evento sin cargo queda como Veterinario y responsable); un test de la
propia regla lo apaga con `pytestmark = pytest.mark.no_default_costs`. Detalle en `docs/API.md § Costos obligatorios al crear`.

## Campos obligatorios al crear y cantidades decimales

Además de los costos, todo campo de negocio que el usuario llena es obligatorio al crear (REST,
importe y `/sync/`) menos las notas y los vínculos opcionales por diseño:
`core/fields.py::RequiredFieldsOnCreateMixin` + `required_on_create = {campo: "El nombre"}` en el
serializer (solo para campos que el modelo deja opcionales). Misma regla que sede y costos: solo
escritura nueva, un registro anterior con el campo vacío se edita sin mandarlo, el `0` vale, no hay
migración de datos. La lista de campos y la de excepciones opcionales (con su motivo) está en
`docs/API.md § Campos obligatorios al crear`; un campo nuevo de un módulo entra en la lista o se
documenta como excepción. Los tests usan los defaults de `conftest.py` (`no_default_costs` los apaga).

Las cantidades de insumos y productos son `DecimalField(12, 3)` (0.5, 1.25): nunca `float` ni `int()`
sobre una cantidad. `core/validators.py::parse_quantity` parsea las del body (`adjust-stock`,
`decrease-stock`), y las de `supplies_used` (JSON) se leen con `Decimal(str(x))`. Detalle en
`docs/API.md § Cantidades con decimales`.

## Stock de un lote: alta, edición y borrado

El servidor es el dueño del efecto de un `ProductionBatch` sobre el stock durante toda su vida, por REST y
por `/sync/`, siempre en la misma transacción que la escritura del lote. Lo descontado es lo guardado: las
líneas de `supplies_used` con `supply_id`, sumadas por insumo (`production.services.batch_supply_totals`).

- **Alta**: descuenta cada línea (`consume_supply_for_batch`; vista REST y `_consume_batch_supplies`).
- **Edición** (`update_batch`, `sync` `before_update=_settle_batch_supplies`): `settle_batch_supplies`
  aplica la diferencia por insumo entre lo guardado, leído de la fila del lote bloqueada, y lo que llega.
  Lo que baja o sale se devuelve (`return_supply_from_batch`), lo que sube o entra se descuenta. Sin
  `supplies_used` en el update no se toca nada.
- **Borrado** (`delete_batch` en DELETE y `bulk-delete`, `sync` `after_delete=_return_batch_supplies`):
  devuelve todo lo descontado.

Reglas que no se rompen: la diferencia sale siempre de lo guardado, nunca de lo que el cliente dice que
había, así que repetir una escritura (un push reenviado) no mueve nada; descontar de más exige el insumo
vivo y en una sede permitida (`consumable_supplies`) y stock suficiente (Caso 3, `requested` = lo que falta
por descontar), y si no, no cambia ni el lote ni ningún insumo; devolver nunca falla, y a un insumo borrado
no se le devuelve nada; las devoluciones son entradas "Producción registrada" sin `unit_cost` y, como el
consumo, mueven `updated_at` del insumo y no su `version`. Un camino nuevo que cambie `supplies_used` o
borre un lote pasa por `settle_batch_supplies`; el cliente nunca ajusta el stock de un lote a mano. No
existe restaurar un lote borrado. Detalle en `docs/API.md § Editar y borrar: el stock sigue al lote`.

## Producción: rama, origen y existencias

Un `ProductionBatch` tiene `branch` (`pecuaria`/`agricola`), `product_type` (fija el prefijo del ID
`PREFIJO-NNN`, `production.models.next_batch_code`) y `product` (texto libre). El catálogo de tipos,
ramas y qué animales o ciclos sirven para cada producto vive en `production/catalog.py`; los tipos
anteriores (`huevo`, `miel`...) se aceptan al escribir (`LEGACY_TYPES`).

- **Origen** (`production.services.validate_batch_origin`, desde el serializer, así que vale por
  REST, importe y `/sync/`): pecuario = `animals` compatibles, en la sede y la ubicación del lote en
  su fecha (`Animal.location_on`); agrícola = un `crop` de la sede que da ese tipo, del que el lote
  toma sede y ubicación. Los lotes anteriores sin origen se editan sin él. En los tests,
  `conftest.py` crea un animal o un ciclo compatible para las altas que no traen origen;
  `pytest.mark.no_default_origin` lo apaga.
- **Existencias**: `status` es derivado (`refresh_batch_status`): `agotado` cuando
  `finance.ledger.available_quantity` (cantidad menos ventas y salidas, más ajustes) llega a 0,
  `anulado` con `voided_at`. Las salidas y ajustes son `BatchMovement` (`record_batch_movement`;
  una venta es un `finance.Sale`). Ningún camino deja el saldo bajo 0: tampoco borrar un ajuste positivo ya usado (`ensure_movement_deletable`) ni bajar la cantidad del lote (`ensure_batch_quantity_fits`). Anular (`void_batch`, y por `/sync/` un update con `voided_at`) borra sus ventas
  y gastos vinculados con sus pagos y devuelve los insumos; un lote anulado no se edita y borrarlo no devuelve nada otra vez.
- **Costo aplicado**: al consumir, cada línea de `supplies_used` guarda el `unit_cost` del insumo
  (`stamp_applied_costs`) y el `StockMovement` lo guarda en `applied_unit_cost` con su `batch`.
  `finance.services._supplies_cost` usa ese valor congelado primero.
- **Ubicaciones**: `facilities.Location` es el catálogo por sede; los registros guardan la ubicación
  como texto y `rename_location` renombra ese texto en todos (con `.update()`, para que
  `Animal.save()` no lo registre como traslado).

## Salud animal: dos fechas, dos estados

`VaccineRecord` describe la dosis **ya aplicada** (`applied_at`, nunca futura, comparada con la fecha local
de Bogotá; `result` = `exitoso`/`reaccion`, `pendiente` solo legible en registros anteriores) y la **próxima
dosis** (`expires_at`, nombre histórico de la columna; estado `next_dose_applied`). `is_expired` =
`not next_dose_applied and expires_at < hoy`; `is_due_soon` = `not next_dose_applied` y hoy..hoy+30.
`result` ya no decide nada sobre la próxima dosis. La regla vive una sola vez (propiedades del modelo y
`health.services.get_filtered_vaccine_records`, que usa también el Panel); una vista nueva que cuente
vencidas o por vencer pasa por ahí. La migración `0012_vaccinerecord_next_dose_applied` marca como
aplicadas (confirmado por el dueño) las próximas dosis pasadas de registros `exitoso`.

`VaccineRecord` es además el **historial de eventos de salud** (`event_type`: vacunación, tratamiento,
revisión, cambio de estado); el nombre del modelo y de la tabla es histórico. `expires_at` es opcional. Todo
lo que crear un evento hace además de guardar la fila (descontar el producto convertido a la unidad del
stock con `inventory.units.dose_to_stock`, enlazar la próxima dosis pendiente, aplicar un cambio de
estado) vive en `health.services.apply_health_event`, y lo que borrar deshace en `undo_health_event`:
REST y `/sync/` llaman a las mismas. El `responsible` de un evento es un usuario del tenant con cargo
(`position`) "Veterinario", comparado sin espacios ni mayúsculas (`validate_responsible`, que cubre REST,
importe y `/sync/`); un registro anterior con otro responsable se edita mientras no lo cambie. Un no-admin
queda como responsable de lo que crea, así que sin ese cargo no puede registrar eventos. La sede y la ubicación del evento salen del historial
`animals.AnimalLocation` en su fecha (`Animal.location_on`), que `Animal.save()` mantiene solo.

## Finanzas de Semilla (resultado, caja y saldos)

`finance/services.py::build_statement_data` calcula, en todos los planes, tres cifras que no se
mezclan (`finance/ledger.py` tiene las reglas):

- **Resultado**: ingresos = solo las ventas registradas (`Sale.total` en el mes de `date`) + venta
  de animales (`Animal.sale_value` en el mes de `exited_at`). El `sale_price` de un lote es un
  estimado y nunca es ingreso. Gastos por categoría: `animales` (`purchase_price` en el mes de
  `acquired_at`), `insumos` (consumo fuera de un lote o de un evento de salud, al `unit_cost` del
  insumo), `salud` (`VaccineRecord.total_cost`: insumo consumido + costo extra), `cultivos`
  (`planting_cost` + `maintenance_cost` en el mes de `planting_date`), `produccion` = **costo de lo
  vendido** (unidades vendidas x costo por unidad del lote), `personal` y `otros` (`Expense` sin
  lote, por categoría). Profesional+ suma `herramientas` (cada `ToolMaintenance` con fecha del mes,
  no solo el último de cada herramienta) y Enterprise `perdidas`. Enterprise reparte el total en
  `costos_fijos` (salarios + gastos generales + herramientas) y `costos_variables` (el resto, sin
  pérdidas); no se suman otra vez.
- **Caja**: cobros (`Payment` `cobro` + venta de animales) menos pagos (`Payment` `pago`) del mes.
- **Saldos** al último día del período: por cobrar (ventas) y por pagar (gastos y compras no
  canceladas), nunca negativos por registro.

Reglas que no se rompen:

- **Comprar no es gasto, es pago.** Una `Purchase` recibida o pagada deja una entrada de stock por
  línea con insumo (`PurchaseItem.stock_movement`, `ledger.receive_purchase`) y sus líneas ya no
  cambian; marcarla pagada registra el `Payment` de lo que falte. Lo que un lote consume y los
  `Expense` ligados a él son su costo, que llega al resultado al venderse. El consumo de un lote o
  de una vacuna (`reason` "Producción registrada" / "Vacuna registrada") no es gasto de insumos.
- **Venta de un lote**: no puede pasar de `ledger.available_quantity` (cantidad del lote menos sus
  ventas vivas). Un `Payment` va ligado a una sola venta, gasto o compra; su `direction` y `facility`
  salen de ese registro y no pasa del saldo pendiente.
- **Personal**: `Worker` es quien cuesta dinero; `responsible` es quien hizo o anotó la actividad.
  Al crearlo, `user` es obligatorio (usuario activo del tenant; la columna sigue nullable para los
  anteriores). Un `WorkLog` o un `Expense` de personal exige un trabajador con cuenta activa y horas
  (`hours_worked > 0`) de esa cuenta en Producción o Salud en la misma sede
  (`finance/serializers.py::_validate_personnel_worker`, REST y `/sync/`). `WorkLog` solo registra horas: el pago cuenta una vez, como
  `Expense` de personal. Un `Expense` ligado a varios eventos de salud se reparte entre ellos para su
  costo directo (`ledger.health_event_costs`).
- **Detalle de cada total**: `GET /finance/summary/detail/?figure=` lista los registros detrás de una
  cifra (`ledger.detail_rows`), con el mismo período y alcance que `/summary/`.
- **Salida de animales**: no se borran, se editan con `exit_reason` / `sale_value` / `exited_at`
  (`animals/serializers.py`); `DELETE` es solo para registros cargados por error y quita la venta de
  las cifras. `valor_hato` solo cuenta los que siguen en el hato (sin salida y no `fallecido`).
- **Costo por lote** (`compute_lote_cost`; el ranking `/finance/batch-costs/` es Profesional+, igual que Compras y Proveedores): `supplies_cost` = insumos consumidos,
  `labor_cost` = `Expense` de personal ligados al lote, `other_cost` = `batch.cost` + los demás
  `Expense` ligados; `revenue` = sus ventas (o `quantity x sale_price` mientras no tenga). Una
  `Sale` o un `Expense` con lote recalculan su `LoteCost` (`finance/signals.py`).
- **Histórico por rango**: `GET /finance/statements/range/` (`StatementRangeView`) llama a
  `generate_statement(persist=False)` con las mismas reglas de plan y alcance que `/statements/`
  (consolidado sin `?facility=`, que un usuario acotado no recibe; de una sede con `?facility=`, para
  quien puede verla); máx. 366 días y `end <= hoy`. Patrimonio
  siempre es de hoy (`equity_as_of`). No persiste jamás.
- **Rentabilidad por cultivo y por animal** (`crop_profitability`, `GET /finance/crop-profitability/`; `GET /finance/animal-profitability/`): Profesional+, como el costo por lote; Semilla, también en prueba, recibe `403`. En la de cultivo cada fila lleva `close_reason`, `closed_at` y `loss_cause`.
- **Cierre de ciclo de cultivos**: no se borran, se editan con `close_reason` / `closed_at` (`crops/serializers.py`); `status` es de solo lectura y lo deriva el cierre; `DELETE` es solo para registros cargados por error.
- Los textos de `_METHODOLOGY` (`calculo`) explican cada cifra en español sencillo; una regla que
  cambia con el plan usa `{nivel: texto}`. Cambia la fórmula y el texto juntos.

## Último acceso (`last_login`)

`accounts.services.touch_last_login` es el único lugar que lo escribe fuera de simplejwt: `force` en todo
login (`generate_tokens_for_user`: Google, confirmación de correo), y con tope de 15 min
(`LAST_LOGIN_THROTTLE`, contra el valor en memoria, `update()` sin tocar otros campos, nunca lanza) en
`JWTAuthenticationWithUser` (actividad) y en `RefreshView`. Un camino nuevo que entregue tokens pasa por
`generate_tokens_for_user`. `PATCH /auth/users/me/`: solo el admin cambia `full_name`, `phone` y `position` (`ADMIN_ONLY_PROFILE_FIELDS`, `403`; reenviar el mismo valor no cuenta); el correo lo cambia cualquier rol (normalizado, único sin distinguir mayúsculas).

## Cambio de contraseña: cierre de sesiones

Cambiar o restablecer la contraseña cierra las sesiones del usuario. `User.session_version` sube en uno en el
mismo `UPDATE` que guarda la contraseña (`accounts.services.set_new_password`, el único camino por el que la API
cambia una contraseña: `ResetPasswordView` y `ChangePasswordView`) y cada JWT lleva el valor que había al emitirlo
(claim `session_version`; la rotación lo conserva y el access lo copia). Un token solo sirve mientras coincide
(`session_is_current`), comparado con el usuario que la autenticación ya cargó, en `TenantMiddleware`,
`JWTAuthenticationWithUser` y `RefreshView` (`SessionTokenRefreshSerializer`): `401` con `code: "token_not_valid"`.
`change-password/` devuelve un par nuevo (`access`, `refresh`) para el dispositivo que hizo el cambio;
`reset-password/` no devuelve tokens. Un token sin el claim (anterior a este cambio) cuenta como `0`. Un camino
nuevo que emita tokens pone el claim (`generate_tokens_for_user` ya lo hace) y uno nuevo que cambie una contraseña
llama a `set_new_password`, nunca a `set_password` a secas. No lo cubre un cambio hecho desde `/lw-console/`.
Detalle en `docs/API.md § Cambio de contraseña y sesiones`.

## Aceptación de los Términos

Cada cuenta guarda cuándo aceptó los textos legales y qué versión (`User.terms_accepted_at`, hora del servidor, y
`User.terms_versions`). Las versiones vigentes viven solo en `accounts/constants.py` (`LEGAL_DOCUMENT_VERSIONS`: la
fecha de "Última actualización" de `/terminos/`, `/privacidad/` y `/habeas-data/`; `TERMS_ACCEPTANCE_DOCUMENTS`: los
que nombra la casilla del cliente, Términos y Política de privacidad): súbelas ahí cuando cambie un texto público.
Un cambio de versión no vuelve a pedir la aceptación: la regla (`accounts.services.terms_acceptance_required`) solo
mira si existe una, y deja fuera a `is_staff`. `register/` exige `accept_terms: true` (`400` en
`errors.accept_terms`); `google/` lo exige solo para crear la cuenta y, sin él, no crea nada y responde `400` con
`code: "terms_required"` (entrar a una cuenta existente no cambia). A quien no tiene constancia (cuentas anteriores,
usuarios invitados) `GET users/me/`, `login/` y `google/` le dicen `terms_acceptance_required: true` y
`POST users/me/accept-terms/` la registra, idempotente (`record_terms_acceptance` conserva la primera) y exenta del
solo lectura y de la cuenta inactiva. El resto de la API no se bloquea: el freno es del cliente, como
`must_change_password`. Un camino nuevo que cree cuentas de clientes pasa `**terms_acceptance_fields(now)` o deja
la cuenta sin constancia a propósito (la invitación). En los tests, `conftest.py` añade `accept_terms` a
`register/` y `google/` cuando no viene; un test de la propia regla lo apaga con
`pytestmark = pytest.mark.no_default_terms`. Detalle en `docs/API.md § Aceptación de los Términos`.

## Estructura de Apps

```
backend/
  core/          # Tenant model, TenantMiddleware, TenantManager, permissions, audit (AuditEvent: append-only trail with IP, `log_action`), validators
  accounts/      # User, PasswordResetToken, EmailConfirmationToken, LoginLocation, VerificationRequest; auth + user management, foto de perfil (avatar.py), verificación (verification.py)
  animals/       # Animal, AnimalLocation (historial de ubicaciones)
  crops/         # Crop; mismo patrón que animals/ (código único entre los vigentes del tenant, borrado suave, import CSV)
  inventory/     # Supply, Tool, ToolMaintenance, StockMovement; units.py (conversión de dosis a la unidad del stock)
  production/    # ProductionBatch (rama, origen en animales o un ciclo de Crop, existencias) y BatchMovement (salidas y ajustes); catalog.py: tipos y compatibilidad
  health/        # VaccineRecord = evento de salud tipado (+ Vacuna/RegistroVacunacion/DosisVacunacion: deprecados, sin ruta en el router, modelos y tablas intactos)
  dashboard/     # métricas agregadas (solo lectura, sin modelos propios)
  finance/       # FinancialStatement, LoteCost, LossRecord, Supplier, Purchase, PurchaseItem, Worker, Expense, WorkLog, Sale, Payment (ledger.py: resultado, caja y saldos); CRUD por plan
  facilities/    # Facility, Location (catálogo de ubicaciones por sede), UserFacilityPermission (autoriza: recorta todo listado con sede, salvo al rol admin, que ve todas; el primer acceso marca `User.facility_access_restricted` y retirar la última sede deja al usuario sin ninguna, no con todas); tope por plan en core/plan_limits.py
  billing/       # Tenant (billing_status, cancelación programada 30 días), PaymentMethod (fuente de pago de Wompi), Payment; cliente HTTP de Wompi (wompi_service.py), webhook y consulta periódica de cobros PENDING
  notifications/ # NotificationPreference, WebPushSubscription (webpush.py), Notification (copia por destinatario, también para el autor, con event_id común); registro genérico en signals.py (SPECS) + activity.py (activity_batch: una importación CSV se resume en una entrada y un push de /sync/ en una por modelo, verbo y sede); destinatarios recortados por la sede del registro (`facility_id` obligatorio, `services.event_recipients`); borrado suave = *_deleted
  exports/       # flujo request/approve/reject/consume de exportación CSV, gated por plan; el Admin de Profesional o Enterprise exporta sin aprobación (services.self_approved_export)
  sync/          # sincronización offline: SYNC_MODELS en services.py (facilities, locations, animals, crops, supplies, tools, suppliers, production_batches, batch_movements, vaccine_records, purchases con items anidados, workers, sales, expenses, work_logs, payments, losses); un modelo nuevo con SyncFieldsMixin se registra ahí, con el rol, el plan y el recorte por sede de su ViewSet
  console/       # panel interno de solo lectura (ops)
  commercial/    # internal commercial API for Lúmina OS (`/internal/commercial/v1/`, LW-STD-IPI, off unless INTERNAL_COMMERCIAL_API_ENABLED): signed service JWT, `/profile` built from the catalog records, outbox of account/subscription/payment events from Tenant and Payment signals (`QuerySet.update()` emits none), daily activity from AuditEvent, `seed_commercial_demo` (local and dev), `docker-compose.os.yml` joins the local OS network as `terracore-api`; docs/API.md § Internal commercial API
  catalog/       # product catalog (pattern of mikairo-back ADR 0016/0017): public read `/api/v1/public/*` (product, features, plans, faqs, parameters; RFC 9457 errors, ETag) for landing, guide and app, and `/internal/catalog/v1/*` for Lúmina OS to edit it (off unless INTERNAL_CATALOG_API_ENABLED; same auth as commercial); contract in `contract/catalog/v1`; `seed_catalog` (copy from the landing, prices from `PLAN_AMOUNTS_CENTS`, limits from `core/plan_limits.py`)
```

## Estructura del Repositorio

```
terracore-back/
  backend/           # proyecto Django — ver "Estructura de Apps" abajo
  docs/               # API.md (contrato de respuesta y endpoints), DEPLOYMENT.md (VPS Hostinger), PRODUCTION_READINESS.md (checklist para abrir producción), roadmap.md (pendientes)
  CONTRIBUTING.md     # branches, commits and checks (the "Branches and commits" section is copied from engineering-standards)
  renovate.json       # Renovate: engineering-standards preset + pip-compile + repo-specific version caps
  ops/                # backup-pg.sh, backup-media.sh, backup-all.sh, restore-pg.sh, install-cron.sh
  deploy.sh           # production deploy script, run by deploy/runner/terracore-deploy from the `deploy` job of .github/workflows/cd-production.yml (deploy-stg.sh is the staging one, run by cd-staging.yml)
  deploy/runner/      # terracore-deploy (CD entry point the terracore-vps runner runs as deploy through sudo) and its sudoers rule; tests in deploy/tests/runner/
  .github/workflows/  # ci.yml (PRs only: lint+test+docker build+gitleaks, no deploy), cd-staging.yml / cd-production.yml (push to stg / main: image job that builds, scans and pushes the backend image to GHCR, then deploy by digest from the terracore-vps runner), deploy-on-dispatch.yml (repository_dispatch from terracore-front, plus workflow_dispatch to re-apply a digest by hand), security.yml (pip-audit + bandit), codeql.yml, validate-pr-base.yml, claude.yml (runs Claude on an issue labeled `dev-ft-ready`), claude-code-review.yml (caller of `lumina-w/agents` `shared-claude-code-review.yml@v5`: Claude reviews every PR with inline comments; not a required check), commit-lint.yml (commitlint on every push, rules in `.commitlintrc.json`), pr-title.yml (PR title against the same `.commitlintrc.json`), promote-dev-to-stg.yml (daily `dev -> stg` promotion PR, merged once the required checks pass, as the `lumina-w-automerge` App), delete-merged-branches.yml and automerge-dev.yml (thin callers of the shared `lumina-w/engineering-standards` workflows at `@v1.0.1`: every 12h delete branches of PRs merged into `dev`; arm merge-commit auto-merge, never squash, on every non-draft PR into `dev` except Dependabot's, as the `lumina-w-automerge` App; required checks still gate the merge)
```

## Deploy — Environments, llaves SSH y el runner self-hosted

Los tres workflows que entran al VPS (`cd-staging.yml`, `cd-production.yml`,
`deploy-on-dispatch.yml`) atan su job de deploy a un GitHub Environment, así que sus
secrets/vars y sus reglas de protección aplican al job y cada deploy queda registrado en el
Environment correspondiente.

| Workflow | Job con `environment:` | Environment | Llave SSH | Runner |
|---|---|---|---|---|
| `cd-staging.yml` | `deploy` | `staging` | ninguna | `[terracore-vps]` |
| `cd-production.yml` | `deploy` | `production` | ninguna | `[terracore-vps]` |
| `deploy-on-dispatch.yml` | `deploy` | `${{ needs.validate.outputs.environment }}` | ninguna | `[terracore-vps]` |

`deploy-on-dispatch.yml` corre en un runner self-hosted registrado en el propio VPS
(usuario de sistema `gh-runner`, en el grupo `docker`) en vez de en un runner hosted de
GitHub por SSH: el datacenter de Hostinger descarta el tráfico SSH entrante desde rangos de
IP de proveedores cloud (Azure, donde corren los runners hosted), sin ninguna regla visible
ni en el firewall del propio VPS ni en el panel de Hostinger — así que un runner hosted nunca
lograba conectar (`dial tcp ...: i/o timeout`, reproducible al 100%). El runner self-hosted
solo necesita salida hacia github.com, no conexión entrante, así que evita el problema por
completo. Since 2026-12-04 `terracore-vps` is an organization-level runner in the runner group
`terracore-deploy` (systemd unit `actions.runner.lumina-w.terracore-vps.service`, same user and
directory, `/home/gh-runner/actions-runner`), which admits only `deploy-on-dispatch.yml` on `dev`,
`stg` and `main`, `cd-staging.yml` on `stg` and `cd-production.yml` on `main`: see
`docs/runner-standard.md` in `lumina-w/engineering-standards`.
The `deploy` job of `cd-staging.yml`/`cd-production.yml` runs there too, but `gh-runner` cannot
write the checkouts (they belong to `deploy`): it runs only
`sudo -n -u deploy /usr/local/sbin/terracore-deploy <stg|prod> <sha> <digest>`
(`deploy/runner/terracore-deploy`, allowed by `deploy/runner/sudoers`). The entry point refuses a
commit that is not on `origin/stg` / `origin/main`, resets the checkout to it and runs
`deploy-stg.sh` / `deploy.sh` with the digest. Install steps in `docs/DEPLOYMENT.md § Deploy runner`.
Their `test` and `image` jobs stay on `ubuntu-latest`.

**`gh-runner` en el grupo `docker` equivale a acceso root sobre el VPS** (Docker no aísla al
usuario que puede hablarle sin sudo). Por eso el runner `terracore-vps` va **solo** en los jobs
`deploy` de `deploy-on-dispatch.yml` (que únicamente dispara el propio `repository_dispatch`
de terracore-front o un `workflow_dispatch` manual de alguien con acceso de escritura a este
repo) y de `cd-staging.yml`/`cd-production.yml` (push a `stg`/`main`). Nunca lo pongas en `ci.yml` ni en ningún job que corra sobre `pull_request`: un PR
externo con ese runner ganaría control del VPS de producción.

No workflow uses SSH anymore. The repo secrets `HOSTINGER_SSH_KEY_STG` and `HOSTINGER_SSH_KEY`
are unused and wait for the owner to delete them, with their keys in
`~deploy/.ssh/authorized_keys`, once a staging and a production deploy have gone through the runner.

`deploy-on-dispatch.yml` está partido en dos jobs porque `environment:` no admite
expresiones que dependan de pasos del propio job — el valor tiene que venir de `needs`:

- `validate` — valida `client_payload.environment` (solo `stg` o `main`) y
  `client_payload.image_digest` (`sha256:` + 64 hex en minúscula), y expone
  `outputs.environment` con el nombre del GitHub Environment: `stg` → `staging`,
  `main` → `production`. Los nombres internos que manda el front (`stg`/`main`, sus
  propias ramas) no son los nombres de los Environments de este repo.
- `deploy` — `needs: validate`, `environment: ${{ needs.validate.outputs.environment }}`,
  y hace el `docker compose up` directamente en el VPS (sin SSH), seguido de
  `nginx -t && nginx -s reload` en el contenedor nginx: nginx resuelve `web` y `front`
  una sola vez al cargar su config, y sin la recarga sigue enviando tráfico a la IP vieja
  del contenedor recreado (502). Conserva el mismo
  `concurrency` group que el job `deploy` de `cd-staging.yml`/`cd-production.yml`, para que
  un dispatch del front y un push directo a `stg`/`main` nunca corran a la vez contra la
  misma ruta del VPS.

`ci.yml` no despliega ni publica imagen, solo hace un build de comprobación, así que no hay
Environment ni llave SSH que declarar ahí. La imagen del backend la construye, escanea (Trivy)
y publica en GHCR el job `image` de `cd-staging.yml` / `cd-production.yml` (tag `stg-<sha>` /
`main-<sha>`), sin `environment:` porque el build no usa secrets. El job `deploy` baja esa imagen
en el VPS por digest: `terracore-deploy` corre `deploy-stg.sh <digest>` / `deploy.sh <digest>`, con el checkout
fijado al commit del build (`DEPLOY_SHA`). Los scripts registran el digest en
`BACK_IMAGE_TAG_STG` (`.env.stg`) / `BACK_IMAGE_TAG` (`.env`) solo después de migrar, y el VPS
ya no construye la imagen de la app (solo nginx). El usuario `deploy` del VPS necesita
`docker login ghcr.io` con un token de solo lectura de paquetes.
`gh-runner` no guarda ningún login: `deploy-on-dispatch.yml` entra a GHCR con el
`GITHUB_TOKEN` del job (`packages: read`) en un `DOCKER_CONFIG` temporal y lo borra al final, así
que el paquete `terracore-front` tiene que dar acceso Read a los Actions de `terracore-back`.
El check `ci / Docker build (backend)` construye `web` y `nginx` con `backend/docker-compose.ci.yml`
(solo CI, inputs `compose-file` / `compose-services` de `ci.yml`): los compose de stg y prod ya no
tienen `build:` y ni siquiera cargan sin `BACK_IMAGE_TAG`.

## CI runner: GitHub-hosted `ubuntu-latest`

Los jobs de CI y automatización de este repo (y de todos los repos de apps, `*-back` y `*-front`)
corren en runners de GitHub `ubuntu-latest`. Los workflows compartidos de `lumina-w/engineering-standards` lo
reciben con `runner-label: ubuntu-latest`. Solo los repos `*-docs` y `*-page` siguen en el runner
efímero de la org `[self-hosted, build, lumina-w]`, que corre un job a la vez para toda la org:
un job de app ahí haría fila detrás de ellos (y se bloquea cuando un job espera checks que
necesitan el mismo runner).

The only exception is the `deploy` job of `deploy-on-dispatch.yml`, `cd-staging.yml` and
`cd-production.yml`, which runs on `terracore-vps` (the production VPS runner) because it deploys
on that VPS; every other job of those workflows runs on `ubuntu-latest`.

## Convención de Branches

Flujo `dev -> stg -> main`. Todo trabajo nuevo parte de `dev`, nunca de `stg` ni `main`.
`.github/workflows/validate-pr-base.yml` enforces the PR direction: base `stg` only accepts
head `dev`, base `main` only accepts head `stg`, and any base other than `dev`/`stg`/`main`
fails. With base `dev` it accepts any head branch name.

La default branch del repo es `dev` (GitHub settings, no está en el repo). No es cosmético:
Renovate (y Dependabot mientras exista `.github/dependabot.yml`) lee su configuración de la
default branch y abre sus PRs contra ella, así que con `dev` por defecto sus PRs nacen con base
válida. Cambiarla a `main` volvería a abrirlos contra `main`, donde `validate-pr-base.yml` los
rechaza porque el head no es `stg`.

Las dependencias las actualiza Renovate con `renovate.json` (raíz): el preset de
`lumina-w/engineering-standards` más el manager `pip-compile` sobre
`backend/requirements/{base,dev}.txt` (recompila con hashes desde el comando del encabezado) y
los topes del repo: Django `<6.1` (django-celery-beat 2.9.0), `redis` `<9` (kombu) y sin subir
mayor ni menor de la imagen `python`. Un tope nuevo va en `packageRules` con su motivo.

Branch protection (GitHub settings, not in the repo) on `dev`, `stg` and `main`: PR required
(0 approvals), `enforce_admins` on, no force-push, no deletion. Required checks on all three:
`validate-base / PR base must follow dev -> stg -> main`, `ci / Lint & test (pytest)`, `ci / Docker build (backend)`,
`ci / gate`, `gitleaks / Secret scan (gitleaks)`. Since `ci.yml`'s `ci` job calls
`lumina-w/engineering-standards`' `shared-ci-django.yml`, its checks report as `ci / <job name>`, not bare
`<job name>`; a required-checks list still carrying the pre-migration bare names never
resolves. `gate` needs every job in that reusable workflow, so it is the one to actually mark
required once `lumina-w/engineering-standards`' repo-sync workflow manages this list (see `rules/flow.json` in
`@lumina-w/dev-standards`); the two others are kept required here in the meantime, since that
workflow does not exist yet. "Up to date before merging" is on only for `dev`. `pr-title / PR title (Conventional Commits)` from `pr-title.yml` is meant to join that list once it has run on a PR. CodeQL, bandit and
pip-audit are informational and never required. Since `ci.yml` sets `test-image-target: dev`,
lint and tests run in `ci / Lint & test (in image)` and `ci / Lint & test (pytest)` reports as
skipped; `ci / gate` covers both. The CD workflows no longer run pytest.

Since nobody can push to `dev`, bring `stg`/`main` back into `dev` through a temporary branch
cut from `dev` with them merged in, opened as a PR against `dev`.

Los PRs de Dependabot corren con el almacén de secrets de Dependabot, no con el de Actions: un
secret que solo exista en Actions les llega vacío. `GITLEAKS_LICENSE` tiene que estar en ambos,
porque `gitleaks / Secret scan (gitleaks)` es required y `enforce_admins` impide saltárselo — sin él ningún
PR de Dependabot se puede mergear.

`dev`, `stg` y `main` tienen historia disjunta entre sí (no son fast-forward unas de otras) —
es un estado conocido y aceptado, no lo "arregles" fusionando o reseteando ramas sin pedir confirmación primero.

<!-- shared-git-flow:start -->

### Shared git flow

@.claude/shared-git-flow.md

<!-- shared-git-flow:end -->

## Migraciones

- Viven en `backend/<app>/migrations/`, una carpeta por app Django.
- Se generan con `python manage.py makemigrations <app>` y deben llevar nombre descriptivo
  (no dejar el autogenerado `0007_auto_...`).
- CI corre `makemigrations --check --dry-run`: un PR que cambia modelos sin generar la
  migración correspondiente falla el build.
- `deploy.sh` corre `manage.py migrate --no-input` contra producción automáticamente en cada
  deploy a `main` — no hay paso manual aparte.

## Comandos (desde `backend/`, con el venv activo)

| Qué | Comando |
|---|---|
| Tests | `make test` (equivale a `python3 -m pytest --tb=short -q`) |
| Lint | `ruff check .` (desde la raíz del repo, no desde `backend/`) |
| Formato | `black --check .` (desde la raíz del repo) — `black .` para aplicar |
| Django system check | `python manage.py check` (equivale a `make check`) |
| Migraciones pendientes | `python manage.py makemigrations --check --dry-run` |
| Dev server | `make dev` |
| Auditoría de dependencias | `pip-audit --requirement requirements/base.txt --strict` |
| Lockfiles | `pip-compile --allow-unsafe --generate-hashes --strip-extras --output-file=base.txt base.in` (y lo mismo con `dev.in` → `dev.txt`), desde `backend/requirements/` con Python 3.14 |

No hay typecheck configurado (sin mypy/django-stubs en `requirements/`) — `ruff` + el
Django system check cubren ese rol. No inventes un paso de typecheck que no existe.

## Convenciones de Código

- Snake_case en Python
- Serializers en `serializers.py`, lógica en `services.py` — no en views
- ViewSets con routers DRF — no vistas function-based salvo excepción justificada
- Variables de entorno vía `.env` — ningún secreto en código
- UUIDs como PK en todos los modelos
- Migraciones siempre con nombre descriptivo

## Contrato de Errores — Reglas Críticas

Handler global: `core/exception_handler.py` (registrado en `REST_FRAMEWORK["EXCEPTION_HANDLER"]`).
Documentación completa del contrato: `docs/API.md § Response Format`.

**Clave raíz siempre `detail` (string):**
```python
# ✅
raise ValidationError({"detail": "El insumo no existe en tu inventario."})
return Response({"detail": "Mensaje claro."}, status=400)
# ❌
raise ValidationError({"error": "..."})           # clave "error"
return Response({"errors": {"detail": "..."}})    # anidado
```

**Errores de campo via `raise ValidationError({campo: msg})`** — el handler los convierte a `{"detail": "...", "errors": {campo: [msg]}}` automáticamente.

**Serializers anidados con `many=True`**: desde DRF 3.18 sus errores salen como objeto indexado
por la posición del elemento inválido (`{"items": {"1": {"unit_cost": [...]}}}`), no como array de
strings. Es la única excepción a `campo -> [mensajes]`; está documentada en `docs/API.md § Caso 2b`.
No fijes `LIST_SERIALIZER_ERRORS_AS_DICT = False` para revertirlo: queda deprecado y DRF lo elimina en 3.20.

**Contexto adicional al mismo nivel que `detail`** (no anidado):
```python
return Response({"detail": "Stock insuficiente.", "available": 5.0, "requested": 10.0}, status=400)
```

**Mensajes: español, segunda persona singular (tú):**
- ✅ "tienes", "debes", "inicia", "revisa"
- ❌ "tenés", "debés", "iniciá", "revisá"

**Logging:** handled exceptions are logged without tracebacks when they may contain credentials or provider responses.

**Restricción de plan**: `ModuleNotAvailableError` (`core/permissions.py`) sale como `403` con el
motivo en `detail` y, al mismo nivel, `code: "module_not_available"`, `current_plan`,
`required_plan` y `upgrade_url` (`docs/API.md § Caso 4`). No le pases un `detail` de tipo dict a
una excepción de DRF: el handler lo lee como errores de campo.

**Textos de la librería**: el handler reemplaza por clase de excepción los mensajes por defecto de
DRF, simplejwt y Django (404 de `get_object_or_404`, 401, 403, 405, 406, 415, 429, cuerpo
ilegible), que llegaban en inglés o en el español de sus catálogos (`_LIBRARY_MESSAGES`,
`_DEFAULT_MESSAGES`); conserva el código HTTP y cabeceras como `Retry-After`. Un mensaje propio
(`raise NotFound("El lote no existe o ya fue eliminado.")`) se respeta. No traduzcas esos textos
vista por vista: una clase nueva de DRF se añade a esas tablas (`docs/API.md § Caso 6`).

**Fuera de DRF**: `handler404` y `handler500` (`config/urls.py` → `core.exception_handler`)
responden con el contrato bajo `/api/` (ruta que no existe, error en un middleware o en una vista
de Django) y dejan la página HTML de Django en `/lw-console/` y `/console/`. Solo actúan con
`DEBUG = False` (`production.py`, `staging.py`).

## Seguridad — Reglas Críticas

1. Ningún endpoint devuelve datos sin validar `tenant_id`
2. JWT requerido en todos los endpoints salvo los de `AllowAny`: `login`, `register`, `confirm-email`, `refresh`, `google`, `forgot-password`, `reset-password`, `waitlist`, `health-check`, el webhook de WhatsApp (`notifications/whatsapp/webhook/`, validado por firma), y `logout` (se autentica con el propio refresh token, que pone en blacklist).
   `/api/v1/schema/`, `/api/v1/docs/` y `/api/v1/redoc/` no son públicas: exigen
   `is_staff` (`SERVE_PERMISSIONS` en `SPECTACULAR_SETTINGS`), por JWT o por la sesión
   de `/lw-console/`. Un admin de tenant (`role=admin`) no es `is_staff` y recibe 403.
   Swagger UI and ReDoc assets are self-hosted (`drf-spectacular-sidecar`, no CDN), and
   `/internal/` routes never appear in the served schema (`core/openapi.py`).
3. Permisos por rol en cada ViewSet — `IsAdminRole`, `IsOperatorOrAbove`, `IsSafeMethodOnly` en `core/permissions.py` ✅
4. Nunca exponer stack traces en respuestas de producción
5. HTTPS obligatorio — no aceptar HTTP en producción
6. FK escribibles hacia modelos con tenant: usar `TenantScopedPrimaryKeyRelatedField`
   (`core/fields.py`), no `PrimaryKeyRelatedField` con `.objects.all()`. Si la FK es
   a `Facility`, usar `PermittedFacilityField` (mismo archivo): además del tenant exige
   una de las sedes permitidas del usuario, o un usuario acotado escribiría en otra sede
7. Endpoint público nuevo: `throttle_scope` obligatorio, y no revelar si un
   email, documento o NIT ya existe más allá de lo imprescindible
8. CORS lo define solo `CORS_ALLOWED_ORIGINS` en Django. Nginx no toca CORS
9. El admin (`/lw-console/`) y el panel (`/console/`) no salen a internet:
   están restringidos por red en nginx y se alcanzan por túnel SSH
10. Las comprobaciones de seguridad fallan cerrado: sin tenant o sin la
    variable de entorno correspondiente se rechaza, no se deja pasar
11. Listado nuevo sobre un modelo con `facility`: pasa por
    `facilities.services.scope_to_permitted_facilities(qs, user)` además del
    filtro de tenant. Sin él, un usuario acotado a una sede ve todas.
    `permitted_facility_ids(user)` da `None` (sin restricción), un conjunto con
    sedes o un conjunto VACÍO (usuario acotado al que se le retiró la última sede):
    compara siempre con `is None`, nunca con `if not ids`, o el vacío se leería
    como "sin restricción"

## Comandos permitidos sin confirmación

Lectura y verificación local: `git status`, `git log`, `git diff`, `git branch -a`,
`make test`, `make check`, `ruff check .`, `black --check .`,
`python manage.py makemigrations --check --dry-run`, `python manage.py check`.

## Nunca Hacer

- Push directo a `dev`, `stg` o `main` — siempre PR (`dev` es la única base válida para ramas
  `feature/`, `fix/`, `chore/`). El merge a `dev` lo hace `automerge-dev.yml` cuando los checks
  requeridos pasan; a `stg` y `main` lo hace la usuaria a mano, nunca Claude
- Tocar `.env`, secretos, `HOSTINGER_SSH_KEY`, `HOSTINGER_SSH_KEY_STG` u otro valor de `secrets.*` de GitHub Actions
- Ejecutar `deploy.sh` o disparar el job `deploy` de `ci.yml` fuera de push a `main`
- Correr `restore-pg.sh` u otro comando destructivo de `ops/` contra una base que no sea local
- Modificar modelos sin migración
- Eliminar campos existentes sin instrucción explícita
- Cambiar la estrategia de multitenancy
- Instalar dependencias sin declararlas en `backend/requirements/base.in` (runtime) o `dev.in`
  (tests y tooling) y recompilar los lockfiles con hashes (`base.txt`, `dev.txt`)
- Escribir lógica de negocio en views ni en serializers
- Crear endpoints que omitan el filtro de `tenant_id`

## Criterios de Tarea Terminada

- `ruff check .` y `black --check .` sin hallazgos, corridos desde la raíz del repo
- `make test` (pytest) en verde
- `python manage.py makemigrations --check --dry-run` sin cambios pendientes si se tocaron modelos
- `python manage.py check` sin errores
- Si el cambio toca dependencias, migraciones, modelos, endpoints, rutas, variables de entorno,
  comandos o CI: este `CLAUDE.md` y `docs/API.md`/`docs/DEPLOYMENT.md` reflejan el cambio
