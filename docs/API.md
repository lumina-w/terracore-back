# TerraCore API Reference

Última actualización: 2026-11-17

## Base URL

```
https://terracoreapp.co/api/v1
```

Local: `http://localhost:8000/api/v1`

## Authentication

All endpoints except those marked **No** require:

```
Authorization: Bearer <access_token>
```

| Token | Lifetime | Notes |
|-------|----------|-------|
| Access | 24 hours | Include in every request |
| Refresh | 180 days | Rotate on use — old token invalidated; each refresh returns a new 180-day token (sliding session) |

### Refresh token cookie

The refresh token never appears in a JSON body. Every response that issues tokens (`login/`,
`google/`, `confirm-email/`, `refresh/`, `users/me/change-password/`) returns `access` in the body
and sets the refresh token as the cookie `tc_refresh`: `HttpOnly`, `Secure` (except local
development, `REFRESH_COOKIE_SECURE`), `SameSite=Strict`, `Path=/api/v1/auth/`, `Max-Age` equal
to the refresh lifetime. The SPA and the API share one origin in every environment, so the
browser sends it with `credentials: "same-origin"` (the `fetch` default).

`refresh/` and `logout/` read the cookie when the body has no `refresh`, and then require the
header `X-TerraCore-Auth: 1` (`403` without it): a cross-site form cannot set a custom header,
and CORS only lets `CORS_ALLOWED_ORIGINS` send it. A `refresh` in the body is still accepted, so a
device that stored its token before this change moves it to the cookie with one call. A refresh
with no token at all is `401` and clears the cookie; `logout/` always clears it.

## Response Format

### Success (2xx)

Each endpoint returns its own shape. Consult the Swagger docs or the specific endpoint section below for the exact fields.

### Error (4xx / 5xx) — Contrato estándar

**Todos** los errores devuelven un objeto con `detail` como clave principal. Nunca hay una clave `error` o `errors` a nivel raíz salvo los casos documentados abajo.

#### Caso 1 — Mensaje simple

```json
{
  "detail": "Mensaje en español claro para el usuario."
}
```

Aplica a: auth, permisos, recursos no encontrados, errores de negocio sin contexto adicional.

#### Caso 2 — Errores de campo (validación de formulario)

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "email": ["El email ya está registrado."],
    "password": ["Debe tener al menos 10 caracteres.", "Debe contener al menos una mayúscula."]
  }
}
```

`errors` solo aparece cuando hay errores a nivel de campo. Cada campo mapea a un array de strings,
salvo los campos de lista anidada descritos en el Caso 2b.
El frontend puede mostrar `detail` como mensaje global y usar `errors[campo]` para destacar campos individuales.

#### Caso 2b — Errores dentro de una lista anidada

Cuando el campo inválido es una colección de objetos anidados (hoy solo `items` en
`POST`/`PUT /api/v1/finance/purchases/`), `errors[campo]` **no** es un array de strings: es un
objeto indexado por la posición del elemento que falló. Los elementos válidos no aparecen.

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "items": {
      "1": {
        "unit_cost": ["Se requiere un número válido."]
      }
    }
  }
}
```

El índice es la posición en el array que envió el cliente, empezando en `0`. En el ejemplo falló
el segundo ítem; el primero y el tercero eran válidos y por eso se omiten.

Esta forma la impone Django REST Framework 3.18 en adelante. Hasta 3.17 el mismo error salía como
un array con una entrada por ítem enviado y objetos vacíos en los válidos, que este backend
terminaba serializando como reprs de Python inservibles para el frontend.

Un error que valide la lista **completa** (por ejemplo, una compra sin ningún ítem) no pasa por
esta forma indexada y conserva el array plano del Caso 2:

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "items": ["La compra debe tener al menos un ítem."]
  }
}
```

#### Caso 3 — Error de negocio con contexto

Algunos errores incluyen datos adicionales junto con `detail` para que el frontend pueda mostrar información precisa sin parsear el string.

**Stock insuficiente:**
```json
{
  "detail": "Stock insuficiente para descontar 10 L de 'Vacuna A'. Disponible: 5 L.",
  "available": 5.0,
  "requested": 10.0,
  "unit": "L"
}
```

**Insumos insuficientes en lote de producción:**
```json
{
  "detail": "Stock insuficiente para uno o más insumos requeridos en el lote. Revisa las cantidades disponibles antes de registrar la producción.",
  "insufficient_supplies": [
    {
      "supply_id": "uuid",
      "supply_name": "Vacuna A",
      "available": 5.0,
      "requested": 10.0
    }
  ]
}
```

**Límite de usuarios o sedes del plan** (`POST /auth/users/`, `POST /facilities/`), `400`:
```json
{
  "detail": "Alcanzaste el límite de 5 usuarios en tu plan SEMILLA. Mejora a Profesional para agregar más miembros a tu equipo.",
  "code": "plan_limit_reached",
  "resource": "users",
  "current_count": 5,
  "limit": 5,
  "plan": "SEMILLA",
  "next_plan": "profesional",
  "upgrade_url": "https://terracoreapp.co/#precios"
}
```
`code` (`plan_limit_reached`) y `resource` (`users` | `facilities`) son la clave estable para
abrir el modal "mejora a `next_plan` para añadir más usuarios/sedes" sin leer el texto.
`next_plan` es el plan al que hay que subir (`profesional` o `enterprise`). Los topes y el
uso actual también viajan antes de intentar el alta, en `GET /billing/status/` → `limits`.

**Sede obligatoria** (crear en animales, cultivos, lotes, insumos, herramientas, compras y
pérdidas; importes CSV; push de `/sync/`), `400`:
```json
{
  "detail": "Selecciona una sede para guardar este registro. Si todavía no tienes una, crea tu primera sede en Sedes.",
  "errors": { "facility": ["Selecciona una sede para guardar este registro. Si todavía no tienes una, crea tu primera sede en Sedes."] }
}
```
El código del error de campo es `facility_required`. `detail` repite el mensaje (en vez del
resumen genérico de campos) para que el cliente lo muestre tal cual y lleve a crear la sede.
Detalle de la regla en [Sede obligatoria](#sede-obligatoria).

#### Caso 4 — Restricción de plan (módulo no disponible)

`403`, con el motivo en `detail` y el contexto al mismo nivel, como en el Caso 3:

```json
{
  "detail": "Módulo no disponible en tu plan",
  "code": "module_not_available",
  "current_plan": "semilla",
  "required_plan": "profesional",
  "upgrade_url": "https://terracoreapp.co/#precios"
}
```

Aplica exclusivamente a endpoints bloqueados por plan (`PlanBasedPermission`); `code` es la clave
estable para distinguirlo de un `403` de rol, que solo trae `detail`.
`current_plan` es `Tenant.plan`, la única fuente del plan: no existe un plan `trial`, un tenant en
prueba se gatea por el plan que está probando.

**Cambio de contrato:** antes este `403` llegaba con el `detail` genérico del Caso 2 ("Hay errores
en los campos enviados...") y el motivo y el contexto dentro de `errors`, cada uno como lista
(`errors.message`, `errors.current_plan`, `errors.required_plan`, `errors.upgrade_url`). Ya no trae
`errors`. Un cliente que lea ambas formas busca el mensaje primero en `errors` y después en `detail`.

#### Caso 5 — Trial expirado (middleware)

```json
{
  "detail": "Tu trial ha expirado. Adquiere un plan para continuar.",
  "recommend_plan": "SEMILLA",
  "redirect": "https://terracoreapp.co/#precios"
}
```

#### Caso 6: errores que no escribe una vista

Los errores que arma el framework y no una vista (sin sesión, sin permiso, recurso que no existe,
método no permitido, cuerpo ilegible, límite de peticiones) responden con el Caso 1 y con estos
textos, siempre en español con "tú". Los decide `core/exception_handler.py` por la clase de la
excepción, así que ninguna vista los repite:

| HTTP | Cuándo | `detail` |
|------|--------|----------|
| `400` | El cuerpo no se puede leer (JSON mal formado) | `"No pudimos leer los datos que enviaste. Revisa el formato e intenta de nuevo."` |
| `401` | Sin credenciales | `"Debes iniciar sesión para acceder a este recurso."` |
| `401` | Token vencido, inválido o en blacklist (con `"code": "token_not_valid"`) | `"Tu sesión expiró. Inicia sesión de nuevo."` |
| `401` | El token es de una sesión que cerró un cambio de contraseña (con `"code": "token_not_valid"`) | `"La sesión fue cerrada. Inicia sesión de nuevo."` |
| `401` | El token es de un usuario que ya no puede entrar | `"Tu sesión no es válida. Inicia sesión de nuevo."` |
| `403` | Sin permiso por rol | `"No tienes permiso para realizar esta acción."` |
| `404` | El recurso no existe o no es de tu tenant | `"El recurso solicitado no existe."` |
| `405` | Método no permitido | `"El método PUT no está permitido en este endpoint."` |
| `406` | Ningún formato de `Accept` está disponible | `"El formato de respuesta que pides no está disponible en este endpoint."` |
| `415` | `Content-Type` no admitido | `"El tipo de contenido que enviaste no es compatible con este endpoint."` |
| `429` | Límite de peticiones (ver [Rate limiting](#rate-limiting)) | `"Demasiados intentos. Espera un momento e intenta de nuevo."` |
| `500` | Error interno | `"Ocurrió un error interno. Por favor intenta de nuevo más tarde."` |

Solo cambia el cuerpo: el código HTTP y las cabeceras (`Retry-After` en el `429`,
`WWW-Authenticate` en el `401`, `Allow` en el `405`) son los de siempre. Un mensaje que escribe
una vista (por ejemplo `404 "El lote no existe o ya fue eliminado."`) se respeta tal cual.

**Cambio de contrato:** antes estos textos eran los de Django REST Framework, simplejwt y Django:
en inglés (`"No Animal matches the given query."`, con el nombre del modelo; `"Token is invalid"`)
o en el español de sus catálogos (`"Solicitud fue regulada (throttled). Se espera que esté
disponible en 59 segundos."`, `"Usted no tiene permiso para realizar esta acción."`,
`"Las credenciales de autenticación no se proveyeron."`). El `401` de un token rechazado ya no
trae la lista `messages` de simplejwt; conserva `code`.

**Rutas que no existen y errores fuera de una vista.** Bajo `/api/`, una ruta que no existe
responde `404 {"detail": "El recurso solicitado no existe."}` y un error que salta fuera de una
vista de DRF (un middleware, una vista de Django) responde
`500 {"detail": "Ocurrió un error interno. Por favor intenta de nuevo más tarde."}`, los dos como
`application/json`, sin la ruta pedida, sin traza y sin nombres internos (`handler404` y
`handler500` en `config/urls.py`). Antes respondían con la página HTML de Django. Fuera de `/api/`
no cambia nada: el admin (`/lw-console/`) y el panel interno (`/console/`) son sitios HTML y
conservan sus páginas de error. Una ruta real pedida sin la barra final sigue respondiendo `301`
a la ruta con barra (`APPEND_SLASH`), y `/health/` conserva su propio cuerpo (`{"status": ...}`).
Django solo usa estos handlers con `DEBUG = False`, que es lo que fijan `production.py` y
`staging.py`; con `DEBUG = True` (solo en local) muestra sus páginas técnicas.

#### Resumen para el frontend

```js
// Cómo consumir cualquier error de la API:
const err = await res.json();

// Siempre hay un mensaje legible, y `detail` siempre es un string:
showToast(err.detail);

// Si hay errores de campo:
if (err.errors) {
  Object.entries(err.errors).forEach(([field, value]) => {
    if (Array.isArray(value)) {
      highlightField(field, value[0]);
    } else {
      // Caso 2b: lista anidada. `value` es { indice: { subcampo: [mensajes] } }.
      Object.entries(value).forEach(([index, itemErrors]) => {
        Object.entries(itemErrors).forEach(([subfield, msgs]) => {
          highlightField(`${field}[${index}].${subfield}`, msgs[0]);
        });
      });
    }
  });
}

// Si hay contexto de stock:
if (err.available !== undefined) {
  showStockInfo(err.available, err.requested, err.unit);
}
```

## OpenAPI / Swagger

Full interactive documentation available at:

| URL | Description |
|-----|-------------|
| `/api/v1/schema/` | OpenAPI 3 schema (JSON/YAML) |
| `/api/v1/docs/` | Swagger UI |
| `/api/v1/redoc/` | ReDoc |

Access is restricted to internal staff (`is_staff`, DRF `IsAdminUser`), set by
`SERVE_PERMISSIONS` in `SPECTACULAR_SETTINGS`. Without credentials the three URLs answer
`401`; an authenticated non-staff user, tenant admins included, gets `403`. They accept a
staff JWT (`Authorization: Bearer ...`) or the Django admin session: log in at
`/lw-console/` (through the SSH tunnel in production) and open the docs on the same host.

They are served by this backend on the app domain of each environment, never on a landing:
`https://app.terracoreapp.co/api/v1/docs/` in production and
`https://stg.terracoreapp.co/api/v1/docs/` in staging (`nginx.prod.conf` and
`nginx.stg.conf` proxy all three paths to `web`). Swagger UI and ReDoc load their assets from
`/static/drf_spectacular_sidecar/` (`drf-spectacular-sidecar`, `SWAGGER_UI_DIST`/`REDOC_DIST`
set to `SIDECAR`), never from a CDN; ReDoc uses `core/templates/core/redoc.html`, which drops
the Google Fonts link of the stock template. Service-to-service routes under `/internal/`
are removed from the served schema by `core.openapi.exclude_internal_endpoints`
(`PREPROCESSING_HOOKS`). `tests/test_api_docs_access.py` covers all of the above.

---

## Endpoints

### Auth — `/api/v1/auth/`

#### POST `/register/`
Crea el tenant, su primera `Company` y el usuario admin (inactivo hasta
confirmar el email). Envía el código de confirmación por email.

`referral_code` es opcional y se valida contra el catálogo `ReferralCode`
(se normaliza con strip + mayúsculas). Uno que no existe o está inactivo es
`400` con `errors.referral_code: ["Código de referido inválido."]` y no se crea
nada (ni tenant ni usuario).

`accept_terms` es obligatorio y solo vale `true`: es la casilla "Acepto los
Términos y la Política de privacidad" del formulario. Ausente, `false`, `null` o
cualquier otro valor es `400` con
`errors.accept_terms: ["Debes aceptar los Términos y la Política de privacidad."]`
y no se crea nada. La cuenta nace con la constancia (ver "Aceptación de los
Términos").

**Body:**
```json
{
  "email": "user@example.com",
  "password": "StrongPass123!",
  "full_name": "Juan García",
  "farm_name": "Finca La Esperanza",
  "accept_terms": true,
  "license_code": "",
  "referral_code": null,
  "phone": "",
  "position": "",
  "documento_tipo": "",
  "documento": "",
  "nit": "",
  "nombre_legal": "",
  "company_direction": ""
}
```

`email`, `password`, `full_name` y `farm_name` son requeridos; el resto es
opcional. `documento_tipo` es `CC` (cédula de ciudadanía), `CE` (cédula de
extranjería), `PA` (pasaporte), `PPT` (Permiso por Protección Temporal), `PEP` (Permiso
Especial de Permanencia), `DIE` (documento de identificación extranjero) o vacío; si viene
`documento` sin `documento_tipo` responde `400` con `errors.documento_tipo`. Formato del
documento por tipo (sin símbolos ni espacios): CC dígitos, 5 a 12; CE alfanumérico, 4 a 15;
PA alfanumérico, 5 a 20; PPT y PEP dígitos, 4 a 20; DIE alfanumérico, 4 a 20; si no cumple,
`errors.documento`. `nit` es opcional; si viene, lleva su dígito de verificación de la DIAN
(`900123456-7`; puntos y espacios se ignoran y se guarda normalizado): sin guion y dígito,
`errors.nit` "Escribe el NIT con su dígito de verificación...", y un dígito que no corresponde,
`errors.nit` "El dígito de verificación del NIT no corresponde.".
`phone` se envía como `+<indicativo> <número nacional>` (`+` + 1 a 3 dígitos de país,
un espacio y 6 a 14 dígitos, p. ej. `+57 3001234567`); otro formato responde `400`
con `errors.phone`. `full_name`, `farm_name`, `nombre_legal`, `position` y
`company_direction` aceptan cualquier letra Unicode (tildes, ñ, ü; p. ej. "José Ángel
Muñoz", "Peñuela & Hijos S.A.S.", "Gerente de Producción", "Cra 45 # 12-30,
Medellín") más la puntuación normal de cada campo (nombre: espacio ' - .; empresa:
dígitos y & . , ' - ( ) / # ° + : @; cargo: dígitos y . , ' - ( ) / &; dirección:
dígitos y . , ' - ( ) / # ° : & +); `<`, `>`, llaves, comillas dobles, `;`, saltos de
línea y similares se rechazan con `400` y el campo en `errors`. `password` pasa por la misma política que `change-password/` y
`reset-password/` (`accounts/services.py:password_policy_errors`, espejo de
`src/lib/password.ts` en el frontend): mínimo 10 caracteres, una mayúscula,
una minúscula y un carácter especial. `documento` y `nit` deben ser
únicos; el mensaje de `documento`/`nit` solo dice que ya está en uso, nunca de
qué tenant, porque el endpoint es público. `license_code` válido activa el
plan de la licencia de una vez (`billing_status="active"`, sin prueba); sin
código el tenant nace en `semilla` con trial de 14 días que corre desde el
registro, sin tarjeta: `trial_ends_at` queda fijado en ese momento (ver
Billing, "Fin de la prueba"). `nombre_legal` vacío toma `farm_name`.

**Response (201):** `{ "detail": "Si la información es válida, revisa tu email para continuar." }`

The response is the same for a new or existing email address. A new account
receives its confirmation code; an existing account receives a registration
notice and its credentials, confirmation code and license remain unchanged.

#### POST `/login/`
Autentica y entrega los tokens. Sin envoltorio `data`: la respuesta es la del
serializer directamente.

**Body:**
```json
{ "email": "user@example.com", "password": "StrongPass123!" }
```

**Response (200):**
```json
{ "access": "<jwt>", "must_change_password": false, "terms_acceptance_required": false }  (refresh in the `tc_refresh` cookie)
```

`terms_acceptance_required` es el mismo valor de `GET /auth/users/me/` (ver
"Aceptación de los Términos").

No incluye ningún dato del usuario ni del tenant: el cliente los pide después
con `GET /auth/users/me/`. Un email/password inválido, un usuario inactivo o
sin tenant responden `400` con el mismo mensaje genérico
(`"Credenciales inválidas."`), para no revelar cuál de los dos falló.

**El correo no distingue mayúsculas.** Al crear una cuenta (`register/`, invitación
de `POST /users/`) se guarda todo en minúsculas, y un correo que solo difiere en
mayúsculas de uno existente es un duplicado. Login, `confirm-email/`,
`resend-confirmation/`, `forgot-password/` y `google/` encuentran la cuenta sin
distinguir mayúsculas, así que las cuentas anteriores, guardadas con la parte local
tal como se tecleó (`Ana@x.com`), siguen funcionando sin migración; si dos filas
difieren solo en mayúsculas, gana la coincidencia exacta.

#### POST `/login-locations/`
Guarda una ubicación aproximada que la persona autorizó compartir al iniciar
sesión. Requiere `Bearer` y solo acepta coordenadas ya redondeadas por el cliente;
no obtiene ubicación por IP ni rastrea a la persona entre accesos.

**Body:**
```json
{ "latitude": 6.25, "longitude": -75.57, "accuracy_meters": 850 }
```

`latitude` admite de -90 a 90, `longitude` de -180 a 180 y `accuracy_meters` es
opcional, de 0 a 50000. Responde `201` sin cuerpo. La consola interna muestra los
registros para análisis de uso.

#### POST `/refresh/`
Rota el refresh token (`ROTATE_REFRESH_TOKENS` + `BLACKLIST_AFTER_ROTATION`):
el que llega queda invalidado y la respuesta trae uno nuevo.

**Body:** `{}` with the `tc_refresh` cookie and `X-TerraCore-Auth: 1`, or
`{ "refresh": "<refresh_token>" }` (one-time migration of a token stored before the cookie).

**Response (200):** `{ "access": "<jwt>" }` and a rotated `tc_refresh` cookie (see "Refresh token cookie").

El refresh de una sesión cerrada por un cambio de contraseña (ver "Cambio de
contraseña y sesiones") responde
`401 {"detail": "La sesión fue cerrada. Inicia sesión de nuevo.", "code": "token_not_valid"}`,
el mismo `401` de un refresh en blacklist. También el de un usuario que ya no
existe, que antes respondía `500`.

#### POST `/logout/`
Blacklist del refresh token, igual que la rotación de `refresh/`. **Público**
(`AllowAny`, sin autenticar el header, `throttle_scope = "auth_logout"`, 30/min):
la credencial es el propio refresh. El cliente suele cerrar sesión con el
access ya vencido, y exigir auth dejaba el refresh vivo sus 180 días.

**Body:** `{}` with the `tc_refresh` cookie and `X-TerraCore-Auth: 1`, or `{ "refresh": "<refresh_token>" }`.
The response always clears the cookie.

**Response:** `205` sin cuerpo; después, `POST refresh/` con ese token responde
`401`. Un `refresh` ausente, vacío o que no es string (o un body que no es
objeto) es `400 {"detail": "Refresh token requerido."}`; uno inválido, vencido,
un access en su lugar o uno ya en blacklist es
`400 {"detail": "Token inválido o expirado."}`.

#### POST `/forgot-password/`
Envía el email de recuperación si la cuenta existe y está activa. Si existe pero
sigue sin confirmar no hay contraseña que recuperar: se le reenvía el código de
confirmación (como `resend-confirmation/`) y no se crea un token de recuperación.

**Body:** `{ "email": "user@example.com" }`

**Response (200):** siempre `{"detail": "Si el email existe, te enviamos un enlace de recuperación."}`,
exista o no la cuenta, para no revelar qué correos están registrados.

#### POST `/reset-password/`
Confirma el cambio de contraseña con el token del email. Es también la ruta
por la que un usuario invitado crea su primera contraseña (el email de
invitación manda al mismo enlace).

**Body:** `{ "token": "<reset_token>", "new_password": "NewPass123!" }`

**Response (200):** `{ "detail": "Tu contraseña se restableció correctamente." }`.
Valida la misma política de contraseña que `register/`. Al guardar limpia
`must_change_password` y quema todos los `PasswordResetToken` pendientes del
usuario, no solo el usado. **Cierra todas las sesiones del usuario** (ver
"Cambio de contraseña y sesiones"): la respuesta no trae tokens, se entra de
nuevo con la contraseña nueva.

#### POST `/confirm-email/`
Verify email address using the 6-digit code from the confirmation email.

**Body:** `{ "email": "user@example.com", "code": "123456" }`

El `email` es obligatorio: el código por sí solo no identifica una cuenta.
Sin él, acertar cualquier código de los 10^6 posibles activaba una cuenta
ajena y devolvía sus JWT. El token se invalida tras 5 intentos fallidos, y
todos los fallos (email desconocido, código incorrecto, código expirado,
token quemado) responden `400` con el mismo mensaje.

**Response (200):** `{ "access": "<jwt>" }` plus the `tc_refresh` cookie, igual que
`login/`.

#### POST `/google/`
Authenticate with Google access token.

**Body:** `{ "access_token": "<google_access_token>", "accept_terms": true }`
(`accept_terms` es opcional, ver abajo)

El token se valida contra `oauth2.googleapis.com/tokeninfo`: su `aud` debe
estar en `GOOGLE_OAUTH_ALLOWED_CLIENT_IDS` (un token emitido para otra app
no sirve) y `email_verified` debe ser verdadero. Si esa variable está vacía
el endpoint rechaza todo, no pasa de largo.

**Response (200):**
```json
{
  "access": "<jwt>", "is_new_user": true,
  "terms_acceptance_required": false,
  "profile": {
    "name": "José Ángel Muñoz", "given_name": "José Ángel", "family_name": "Muñoz",
    "phone": "+57 3001234567", "picture": "https://...", "locale": "es-419",
    "email": "jose@gmail.com"
  }
}
```
Un email de Google que no existe todavía crea tenant (plan `semilla`, trial de
14 días con `trial_ends_at` fijado desde el alta, igual que el registro) y
usuario admin activo de una vez, sin paso de confirmación. El `full_name` del
usuario nuevo es el nombre real de Google (sin el email como nombre salvo que
Google no lo dé); el tenant nace con el nombre provisional "Mi finca", que el
onboarding reemplaza con `farm_name` (`PATCH /users/me/`).

**Crear la cuenta exige `accept_terms: true`.** Si el correo de Google no tiene
cuenta y la petición no lo trae (o trae `false`), no se crea nada y la respuesta
es `400 {"detail": "Debes aceptar los Términos y la Política de privacidad.", "code": "terms_required"}`.
El cliente muestra la casilla y repite la petición con el mismo `access_token` y
`accept_terms: true`: el token de Google no es de un solo uso, sirve mientras no
venza (alrededor de una hora). Si venció entre las dos peticiones, la segunda es
el `400` de siempre de un token inválido (`"Token de Google inválido."`, sin
`code`) y tampoco crea nada: la persona vuelve a elegir su cuenta de Google.
Entrar a una cuenta que ya existe no cambia y no necesita `accept_terms` (si
llega, se ignora: la aceptación de una cuenta existente se registra con
`users/me/accept-terms/`). Un valor que no es booleano es `400` en
`errors.accept_terms`.

`profile` es lo que Google expone del dueño del token y solo se devuelve tras
validar `aud` y `email_verified`; cada campo es `null` si Google no lo da.
`name`, `given_name`, `family_name`, `picture` y `locale` salen de `userinfo`;
`phone` solo existe en la People API (`people/me?personFields=phoneNumbers,names`) y
exige que el access token traiga el scope
`https://www.googleapis.com/auth/user.phonenumbers.read`. Esa consulta es
best-effort (timeout de 3 s): un 401/403, un timeout, un error o la ausencia de
número dejan `phone: null` y el login sigue. El teléfono se normaliza a
`+<país> <número>` (E.164 se separa por indicativo; uno nacional de 10 dígitos
se asume `+57` salvo que el `locale` indique otra región, en cuyo caso `null`). No
se registran el token ni los datos personales. Un usuario nuevo con teléfono lo
guarda en `phone`. Throttle `auth_google` sin cambios.

#### POST `/resend-confirmation/`
Re-send email confirmation.

**Body:** `{ "email": "user@example.com" }`

Responde siempre `200` con el mismo mensaje, exista o no la cuenta y esté o
no confirmada, para no revelar qué correos están registrados. Limitado a 3
reenvíos por hora por email (`429` al superarlo).

#### GET, POST `/users/`
Lista o crea usuarios del tenant. **Requiere auth**; `POST` exige rol Admin.

`GET` acepta `?position=<texto>` (contiene, insensible a mayúsculas). La forma
de cada fila depende de quién pregunta: un Admin ve
`{id, code, full_name, email, role, phone, position, documento_tipo, documento,
company_direction, is_active, date_joined, last_login}`; cualquier otro rol
recibe la vista reducida `{id, code, full_name, role, position, is_active}`
que usan los selectores de responsable (Producción) y veterinario (Salud
Animal), sin correo, teléfono ni documento de sus compañeros.

`POST` (Admin, body `full_name`, `email`, `role`, `phone`, `position`,
`documento_tipo` y `documento` requeridos; `date_joined` opcional; mismas validaciones
de nombre, cargo, teléfono y documento que `register/`; `PATCH /users/{id}/` también
acepta `documento_tipo` y responde `400` por campo si vacía `full_name`, `phone`, `position`,
`documento_tipo` o `documento`; los que no se envían no se exigen, así un usuario anterior
sin esos datos se sigue editando) crea la cuenta con
contraseña inutilizable y le envía un enlace de invitación (mismo mecanismo
que `forgot-password/`). Responde
`201 {"user": <fila admin>, "email", "invitation_sent": true, "detail"}`. Alta y envío
son atómicos: si el correo no sale, no queda usuario ni token (tampoco consume cupo del
plan) y responde `400 {"detail": "No pudimos enviar el correo de invitación, así que no
creamos el usuario...", "code": "invitation_email_failed", "invitation_sent": false}`.
Es un 400 a propósito, no un 5xx: el cliente reintenta o encola los 5xx/429/408 como si
fueran fallos de red, y aquí no se guardó nada; el admin debe revisar el correo y repetir. El correo es el de invitación ("Te invitaron a TerraCore") con el enlace para
crear la contraseña, que vence a los 7 días (`PasswordResetToken.expires_at`; el de
`forgot-password/` sigue venciendo a la hora). El envío usa un timeout
corto por operación SMTP (`INVITATION_EMAIL_TIMEOUT`, 5 s por defecto; `EMAIL_TIMEOUT` sigue en
15 s para el resto de correos), para que la petición del admin no espere de más a un relay que no responde. En plan Semilla, `role` omitido o distinto de
Admin/Operario es `400` (el rol Colaborador no existe en ese plan); reenviar
el rol que el usuario ya tiene sí se permite. `email` duplicado es `400`.
Semilla tope 5 usuarios, Profesional tope 10, Enterprise sin tope (Caso 3 del
contrato de errores, "Límite de usuarios o sedes del plan"; topes en `core/plan_limits.py`).

#### GET, PATCH, DELETE `/users/{id}/`
Detalle, edición (Admin) o baja definitiva (Admin, hard-delete) de un usuario
del tenant. `PATCH` acepta los mismos campos que `POST /users/` más
`is_active`; un Admin no puede cambiarse su propio `role` ni `is_active`
(`403`), y `DELETE` sobre la propia cuenta también es `403`. Tampoco puede cambiar el
`role` ni el `is_active` de otro Admin (reenviar el valor actual no cuenta como cambio) ni
eliminarlo: `403` con `"No puedes modificar ni eliminar a otro administrador."`. El resto
de campos de otro Admin sí se editan. Como ningún Admin puede quitarle el rol, desactivar
o eliminar a otro ni a sí mismo, el tenant nunca se queda sin admin por esta vía.

#### POST `/users/{id}/reset-password/`
Admin envía un enlace de restablecimiento a otro usuario del tenant.
Apuntar a la propia cuenta es `403` ("Usa 'Cambiar contraseña' en tu
perfil."). Reenvía el correo de invitación/acceso (enlace de 7 días). Respuesta `200`:
`{"detail": "Enlace enviado a {email}.", "invitation_sent": true}`. Si el correo no sale,
`400` con `{"detail": "No pudimos enviar el correo a {email}...", "code": "invitation_email_failed",
"invitation_sent": false}` (no se deja el token creado; mismo contrato que la invitación y mismo
timeout corto `INVITATION_EMAIL_TIMEOUT`). Es 400 y no 5xx porque el cliente reintenta los 5xx.

#### GET `/users/me/`
Return authenticated user profile. **Requires auth.**

```json
{
  "id": "uuid", "code": "string", "full_name": "string", "email": "string",
  "role": "admin|operator|colaborador", "phone": "string", "position": "string",
  "documento_tipo": "CC|CE|PA|PPT|PEP|DIE|\"\"", "documento": "string", "company_direction": "string", "avatar": "/media/avatars/<uuid>.webp|null",
  "is_active": true, "date_joined": "YYYY-MM-DD", "last_login": "ISO 8601|null",
  "tenant_name": "string", "farm_name": "string", "nit": "string",
  "trial_status": "string", "subscription_status": "string",
  "trial_start_date": "ISO 8601|null", "trial_end_date": "ISO 8601|null",
  "is_trial_expired": false, "days_remaining": 0,
  "must_change_password": false, "has_usable_password": true,
  "terms_acceptance_required": false
}
```

**`last_login` ("Último acceso")** es de solo lectura y significa la última vez que la persona usó la
app: se actualiza en todo login (contraseña, Google, confirmación de correo), en cada `POST
/auth/refresh/` correcto (las sesiones de 180 días solo se renuevan) y en la actividad autenticada, con
tope de una escritura por usuario cada 15 minutos (se compara con el valor guardado, sin una lectura
extra). Un usuario que nunca entró sigue en `null`; los valores existentes se conservan.

`has_usable_password` es solo lectura: `false` en una cuenta creada con Google que
aún no define contraseña (ver `change-password/`).

`terms_acceptance_required` es solo lectura: `true` cuando a la cuenta le falta
aceptar los Términos (ver "Aceptación de los Términos"). Se apaga con
`POST users/me/accept-terms/`, no con `PATCH`.

No incluye el plan: vive solo en `Tenant.plan` y se lee en `GET /billing/status/`.

`farm_name` es el nombre de la finca/empresa que el usuario escribió: el del registro
manual (`Tenant.name`, cualquier nombre válido, incluido "Mi finca") o el que puso después.
En una cuenta creada con Google, mientras `Tenant.name_is_provisional` sea `true` (la
marca se pone solo en ese alta y se apaga al guardar un `farm_name` real), `farm_name`
viene `""`; `tenant_name` sigue devolviendo el nombre real del tenant. Guardar el perfil
con `farm_name` vacío no renombra el tenant ni apaga la marca. La migración
`core/0013_tenant_name_is_provisional` marca los tenants de Google ya existentes que
siguen con "Mi finca" (misma razón social y admin con contraseña inutilizable); un
usuario de Google que ya fijó una contraseña sin cambiar el nombre queda sin marcar.

#### PATCH `/users/me/`
Update profile fields. **Requires auth.**

Cualquier rol puede editar `email`, `documento_tipo` y `documento`. `avatar` es de solo lectura
aquí (se ignora si llega): la foto cambia solo con `users/me/avatar/`. `email` se normaliza
(minúsculas) y no puede ser el de otra cuenta, sin distinguir mayúsculas (`400` con `errors.email`);
reenviar el propio no cuenta. `full_name` (el "nombre de usuario"; no hay un username aparte, el login
es el correo), `phone` y `position` (cargo) solo los cambia el **admin**: otro rol que mande alguno con
un valor distinto recibe `403` ("Solo un administrador puede cambiar el nombre / el teléfono / el cargo
de su cuenta."); reenviar el mismo valor (el formulario manda todo) no cuenta. El nombre se valida solo si cambia
(`validate_person_name`, `400` con `errors.full_name`) y se lee en vivo en la lista de usuarios, las
notificaciones y la auditoría (no hay copia que actualizar). Mismas reglas que `register/` para
nombre, cargo, empresa, dirección, teléfono (`+57 3001234567`) y documento por tipo
(`documento_tipo` + `documento` se validan juntos, con el valor que ya tiene el
usuario para el que no se envía). Un valor ya guardado que llega igual no se
revalida: un usuario anterior con teléfono sin indicativo o documento sin tipo
sigue pudiendo leer y editar otros campos; solo se valida lo que cambia. Solo un Admin puede además enviar `farm_name` (renombra
el tenant), `nit`, `company_direction` y `nombre_legal` (van a la primera
`Company` del tenant, creándola si no existe); en otro rol esos campos se
ignoran en silencio, no es un error. `nombre_legal` no viaja en la respuesta
de `GET`/`PATCH` (vive en `Company`, no en el usuario), pero sí se puede
escribir. `nit` sigue la regla del dígito de verificación de `register/`; el NIT que la
empresa ya tiene y llega igual no se revalida (NIT guardados antes de la regla).

#### GET / POST `/verification/`
Verificación opcional de identidad y NIT del tenant, revisada a mano por el equipo. Solo
**admin** (`403` para otro rol). `GET` responde
`{status: "none|pending|approved|rejected", submitted_at, reviewed_at, rejection_reason,
identity_verified, company_verified}`. `POST` (`multipart/form-data`, throttle
`profile_verification`, 10/hora) recibe `id_front` e `id_back` (fotos JPG/PNG/WEBP del
documento, se recodifican a WEBP de máximo 2000 px sin metadatos), `rut` opcional (PDF por
su firma `%PDF-`, o foto) y `consent=true` (autorización de tratamiento de datos, Ley 1581);
máximo 5 MB por archivo; responde `201` con el estado. Errores: sin `consent`,
`errors.consent`; sin documento guardado en el perfil, `detail`; `rut` sin NIT guardado,
`errors.rut`; archivo inválido o pesado, `errors.<campo>`; ya hay una en revisión, `detail`.
La solicitud guarda una copia del nombre, el documento y el NIT contra los que se revisa.

Los archivos van a `PRIVATE_MEDIA_ROOT` (nunca bajo `/media/`) y solo el staff los ve en
`/lw-console/` (Verification requests): un enlace por archivo a
`/lw-console/verification/<id>/<campo>/`, solo `is_staff`, con `nosniff` y `no-store`.
Aprobar (acción del listado) o rechazar (escribir el motivo y guardar) borra los archivos y
deja el resultado: quién, cuándo y el motivo del rechazo, que el admin ve en su perfil. Cada
admin activo del tenant recibe además `verification_approved` o `verification_rejected` (con el
motivo) en la campana y, si lo tiene activado, por WhatsApp (categoría `verification`).
`company_verified` es `true` solo si la solicitud aprobada traía el RUT.

#### POST / DELETE `/users/me/avatar/`
Foto de perfil propia, cualquier rol. `POST` en `multipart/form-data` con el archivo en
`avatar`; `DELETE` la quita. Ambos responden `200` con el perfil de `GET /users/me/`.
Throttle `profile_avatar` (20/hora).

- Máximo 2 MB (`400`, `errors.avatar`: "La foto pesa más de 2 MB.").
- El tipo se decide por el contenido, decodificado con Pillow, nunca por el nombre ni el
  `Content-Type`: solo JPEG, PNG o WEBP; cualquier otra cosa (GIF, SVG, HTML, PDF, texto) es
  `400` "Sube una foto JPG, PNG o WEBP.". Más de 8000 px por lado o 25 MP es `400` (bomba de
  descompresión).
- Nunca se guarda el archivo subido: se guarda un WEBP nuevo hecho solo con los píxeles
  (orientación EXIF aplicada, máximo 512 px, sin EXIF ni bytes extra), con nombre
  `avatars/<uuid>.webp`. La foto anterior se borra.
- `avatar` sale como url relativa (`/media/avatars/<uuid>.webp`) o `null` en `users/me/`,
  `GET /users/`, el directorio reducido y el detalle de usuario. nginx sirve `/media/` con
  `X-Content-Type-Options: nosniff` y una CSP `default-src 'none'; img-src 'self'; sandbox`.
- Sin conexión no se encola (el cliente pide conexión).

#### POST `/users/me/change-password/`
Body: `{"current_password": "...", "new_password": "..."}`. `current_password`
incorrecta o `new_password` fuera de la política son `400`. Una cuenta sin
contraseña usable (`has_usable_password: false` en `GET /users/me/`, típica del
registro con Google) define la primera con solo `new_password`: no se le pide
`current_password`; la política sigue aplicando. Con contraseña usable,
`current_password` es obligatoria. El backend solo
define `POST`; un `PUT` a esta ruta responde `405`. Respuesta:
`{"detail": "Contraseña actualizada correctamente.", "access": "<jwt>"}` and a new `tc_refresh` cookie.
**Cierra todas las sesiones del usuario, también la de la petición** (ver "Cambio
de contraseña y sesiones"): el cliente tiene que guardar el par de la respuesta
para seguir dentro; el access y el refresh que tenía dejan de servir. Un cambio
rechazado (`400`) no cierra nada ni trae tokens.

#### POST `/users/me/accept-terms/`
Deja constancia de que el usuario autenticado aceptó los Términos y la Política
de privacidad. Body: `{"accept_terms": true}`; cualquier otra cosa es `400` con
`errors.accept_terms`. Respuesta:
`{"detail": "Registramos tu aceptación.", "terms_acceptance_required": false, "terms_accepted_at": "ISO 8601"}`.
Idempotente: aceptar dos veces responde `200` y conserva la primera constancia
(fecha y versiones). Responde también en una cuenta de solo lectura (prueba
vencida, mora) y en una inactiva, que a las demás escrituras les contestan
`403`: aceptar es de la persona, no del tenant.

#### GET, POST `/companies/`
Datos legales del tenant (`nit`, `nombre_legal`, `direction`,
`codigo_licencia`, `created_at`). **Solo Admin**, también para leer: llevan el
NIT y el código de licencia del tenant, que no son datos para operarios ni
colaboradores. Sin tope por plan (a diferencia de las sedes).

#### Tenant inactivo

Un tenant con `Tenant.active=False` (hoy solo se pone a mano desde el admin:
una prueba vencida sin tarjeta ya no desactiva la cuenta, ver Billing, "Fin de
la prueba") responde `403 {"detail": "...", "code": "tenant_inactive"}`
en **todo** endpoint, salvo el allowlist que necesita para entender qué pasa y
reactivarse: las rutas públicas (`login`, `register`, `refresh`,
`confirm-email`, `resend-confirmation`, `google`, `forgot-password`,
`reset-password`, `waitlist`, `health-check`, `billing/webhook/`), las de la
propia cuenta (`logout`, `users/me/change-password/`, `users/me/accept-terms/`), `billing/activate/` (lo
que vuelve a poner `active=True`) y, de solo lectura, `GET billing/status/` y
`GET users/me/`.

#### Token con `tenant_id` inválido o ausente

Un JWT bien firmado sin claim `tenant_id`, o cuyo `tenant_id` no es un UUID, no
existe o no es el tenant del usuario (o cuyo usuario ya no está activo),
responde
`401 {"detail": "Tu sesión no es válida. Inicia sesión de nuevo.", "code": "token_not_valid"}`
en todo endpoint salvo las rutas públicas de la lista anterior (y `logout`),
que lo ignoran. Antes respondía `500` (id no UUID) o seguía sin tenant, y
`auth/users/` listaba los usuarios sin tenant.

Todos los tokens que emite la API llevan el claim (`login`, `register`,
`confirm-email`, `google`, y `refresh` lo copia). Un usuario staff sin tenant no
obtiene un JWT utilizable: abre `/api/v1/schema/`, `/docs/` y `/redoc/` con la
sesión de `/lw-console/`, que no usa JWT.

#### Cambio de contraseña y sesiones

Cambiar la contraseña cierra las sesiones abiertas del usuario. La sesión
deslizante de 180 días no cambia; lo que cambia es que deja de sobrevivir a un
cambio de contraseña.

| Qué pasa | Sesiones que se cierran | Tokens en la respuesta |
|---|---|---|
| `POST reset-password/` (enlace de recuperación o de invitación) | Todas las del usuario | No |
| `POST users/me/change-password/` | Todas las del usuario; el dispositivo que hizo el cambio sigue con el par nuevo | `access` y `refresh` |
| `POST users/{id}/reset-password/` (un admin envía el enlace) | Ninguna, hasta que el enlace se usa | No |

**Mecanismo.** `User.session_version` (entero, `0` al crear) sube en uno en el
mismo `UPDATE` que guarda la contraseña (`accounts.services.set_new_password`).
Cada JWT lleva el valor que había al emitirlo en el claim `session_version`:
lo ponen `login`, `confirm-email`, `google` y `change-password`, la rotación de
`refresh/` lo conserva y el access lo copia del refresh. Un token solo sirve
mientras su valor coincide con el del usuario
(`accounts.services.session_is_current`), y eso se comprueba en tres sitios:
`TenantMiddleware`, `JWTAuthenticationWithUser` (toda la API REST y `/sync/`) y
`refresh/`. No hay consulta adicional por petición: se compara con el usuario
que la autenticación ya cargó. Es un contador y no una fecha contra `iat`
porque `iat` va en segundos enteros y no distinguiría un token emitido en el
mismo segundo que el cambio del par nuevo.

**Respuesta de una sesión cerrada.** Access:
`401 {"detail": "Tu sesión no es válida. Inicia sesión de nuevo.", "code": "token_not_valid"}`
en todo endpoint que no sea público (también en una cuenta inactiva o de solo
lectura, que a una sesión abierta le responderían `403`). Refresh: `401` con el
mismo `code` (ver `refresh/`). Los otros usuarios del tenant no se ven afectados.

**Sesiones anteriores a este cambio.** Sus tokens no traen el claim y cuentan
como `0`: siguen sirviendo tras el despliegue y se cierran, como las demás, con
el primer cambio de contraseña del usuario.

**Fuera de alcance.** Una contraseña cambiada desde `/lw-console/` (admin de
Django) o con `manage.py changepassword` no pasa por `set_new_password` y no
cierra las sesiones JWT del usuario.

#### Aceptación de los Términos

Cada cuenta guarda la constancia de que la persona aceptó los textos legales:
`User.terms_accepted_at` (hora del servidor) y `User.terms_versions` (la versión
de cada documento que nombra la casilla del cliente, "Acepto los Términos y la
Política de privacidad").

| Documento | Página pública | Versión vigente | Se guarda con la aceptación |
|---|---|---|---|
| Términos (`terminos`) | `/terminos/` | `2026-07-18` | Sí |
| Política de privacidad (`privacidad`) | `/privacidad/` | `2026-09-24` | Sí |
| Habeas Data (`habeas_data`) | `/habeas-data/` | `2026-05-06` | No: la casilla no lo nombra |

La versión es la fecha de "Última actualización" de la página. Viven en un solo
lugar, `accounts/constants.py` (`LEGAL_DOCUMENT_VERSIONS` y
`TERMS_ACCEPTANCE_DOCUMENTS`): **cuando cambie un texto público hay que subir ahí
su fecha en el mismo despliegue**. **Un cambio de versión no vuelve a pedir la
aceptación**: lo único que se le exige a una cuenta es tener una, cualquiera que
sea su versión (`accounts.services.terms_acceptance_required`).

| Cómo llega la cuenta | Cuándo acepta |
|---|---|
| `POST register/` | En el alta: `accept_terms: true` es obligatorio |
| `POST google/` con un correo sin cuenta | En el alta: sin `accept_terms: true` responde `terms_required` y no crea nada |
| Invitada por un admin (`POST users/`) | Al entrar por primera vez, con contraseña o con Google |
| Anterior a este cambio | La próxima vez que entre |

A las dos últimas `GET users/me/` (y las respuestas de `login/` y `google/`) les
dicen `terms_acceptance_required: true`, y `POST users/me/accept-terms/` la
registra. **El resto de la API no se bloquea** por eso: quien frena es el
cliente, igual que con `must_change_password`. El personal interno (`is_staff`)
queda fuera: para ellos el valor es siempre `false`, y `/lw-console/` y
`/console/` no lo miran.

**Clientes anteriores.** Un frontend en caché de antes de este cambio no manda
`accept_terms`: su registro con correo recibe el `400` de campo y su alta con
Google el `terms_required`, hasta que se actualice. Entrar a una cuenta que ya
existe le sigue funcionando.

---

### Importación desde Excel (`.xlsx`)

Los `POST .../import/` de Animals, Crops, Inventory (`supplies` y `tools`),
Production y Health aceptan los mismos datos de dos formas, con el mismo contrato
de respuesta (`SUCCESS` `201`, o `VALIDATION_FAILED` `400` con `error_rows` y el
detalle por campo) y las mismas validaciones por fila:

- `application/json` con `{"records": [...]}` (lo que ya enviaba el cliente, que
  lee el CSV en el navegador);
- `multipart/form-data` con el libro de Excel en el campo `file`.

Con `file` el servidor lee la **primera hoja**: la primera fila es el
encabezado y cada nombre es un campo de la API (`code`, `type`, `birth_date`,
...; en Health también `animal_code`), sin distinguir mayúsculas. Una columna que
no es un campo escribible del recurso (`id`, `tenant`, o un nombre inventado) es
`400` con la lista de columnas válidas. Las celdas vacías se omiten, como un
opcional que el cliente no envía; las filas totalmente vacías se saltan; las
fechas de Excel salen como `YYYY-MM-DD` y los números como texto (`445.5`,
`1001`). `row` en los errores cuenta filas de datos (la primera bajo el
encabezado es la 1).

Límites y rechazos (todos `400 {"detail": ...}`, nunca se crea nada):

| Caso | Regla |
|------|-------|
| Tipo | Se decide por el contenido, no por el nombre ni el `Content-Type`. Solo un `.xlsx` (ZIP OOXML con `xl/workbook.xml`) |
| `.xls` (OLE2, Excel 97-2003) | Rechazado |
| `.xlsm` (con `vbaProject.bin`) | Rechazado: no se admiten macros |
| Tamaño | Maximum 5 MB per JSON body or uploaded XLSX file, and 50 MB uncompressed XLSX |
| Filas / columnas | Máximo 5000 filas de datos y 50 columnas |
| Fórmulas | Nunca se evalúan: se lee el valor que Excel guardó (`openpyxl` con `read_only` y `data_only`) |

JSON and XLSX imports share the same row and column limits. Import endpoints allow
20 requests per hour per user.

La autorización, el tope de plan y el aislamiento por tenant son los del endpoint
sin cambios: solo Admin importa, y el tenant sale del JWT.

### Costos obligatorios al crear

Todo módulo operativo exige su costo al **crear** un registro (misma idea que la
[Sede obligatoria](#sede-obligatoria)), por REST, por importe (`records` o `.xlsx`) y por el push
de `/sync/`: el `0` es válido y significa "sin costo" (autoconsumo, animal nacido en la finca); vacío,
`null` o ausente es un `400` por campo (`errors.<campo>`, código `required`, mensaje en español que
pide escribir 0), y un valor negativo también (`"... no puede ser negativo."`).

| Módulo | Campo(s) obligatorios al crear |
|--------|--------------------------------|
| Cultivos | `planting_cost`, `maintenance_cost` |
| Animales | `purchase_price`, `acquired_at` |
| Insumos | `unit_cost` |
| Herramientas | `purchase_cost`, `maintenance_cost` (también aunque Semilla no incluya Herramientas) |
| Salud animal | `treatment_cost` (columna "Costo" del CSV) |
| Producción | `cost`, `sale_price` |

Solo rige al crear: un registro anterior con el campo en `null` se sigue leyendo y editando sin
mandarlo (las columnas siguen siendo nullable, no hay migración de datos). Quitarle el costo a un
registro que ya lo tiene (`null` explícito en un update) también se rechaza. En un importe, una fila
sin el costo falla con el resto del archivo (`400`, `errors[].fields.<campo>`); en `/sync/` el alta
va a `rejected` con `errors.<campo>`. En producción, `cost` es el costo **adicional** del lote (mano de
obra, transporte...), sin los insumos, y `sale_price` es el precio por unidad.

### Campos obligatorios al crear

Además de los costos, **todo campo de negocio que el usuario llena es obligatorio al crear**; solo
las notas y los vínculos opcionales por diseño quedan libres. Mismo enfoque que la sede y los costos:
validación en el serializer, solo escritura nueva, por REST, por importe y por `/sync/`; un campo
vacío, `null`, `""` o ausente es `400` con `errors.<campo>` (código `required`, texto "Campo obligatorio: la
variedad.") y el `0` es un valor válido. Un registro anterior con el campo vacío se lee y se edita
sin mandarlo (sin migración de datos: las columnas siguen nullable); vaciar un campo que ya tiene valor
sí se rechaza.

Campos que se **añadieron** a la lista de obligatorios (los demás ya lo eran por el modelo):

| Módulo | Obligatorios nuevos al crear |
|--------|------------------------------|
| Cultivos | `name`, `variety`, `location` |
| Insumos | `quantity`, `min_quantity` |
| Herramientas | `last_maintenance` |
| Producción | `hours_worked` |
| Salud animal | `event_type`, `responsible`, `hours_worked`, `dose`, `unit` |
| Proveedores | `nit` (con su dígito de verificación, `900123456-7`, como el de la cuenta; uno guardado antes de la regla se conserva mientras no se edite), `contact_name`, `phone`, `email`, `address` |
| Compras | `invoice_number`; cada ítem: `description`, salvo que traiga `supply` |
| Pérdidas | `quantity` |

**Se dejan opcionales a propósito** (y por qué):

- Notas: `Animal.note`, `Crop.note`, `Supply.nota`, `Tool.notes`, `ProductionBatch.notes`,
  `Purchase.notes`, `Supplier.notes`, `LossRecord.notes`. `LossRecord.description` (qué se perdió)
  también es opcional.
- `code` de insumos, herramientas y vacunas: identificador asignado, puede quedar vacío.
  El `code` de una herramienta es único entre las herramientas vigentes del tenant (uno vacío no
  choca y una borrada lo libera): REST, importe y `/sync/` responden `400` en `errors.code` con
  "Ya existe una herramienta con este código.". `Tool.notes` admite hasta 500 caracteres.
- `Supply.supplier` y `Supply.last_purchase`: un insumo puede estar en la finca sin una compra
  registrada (la carga inicial); una compra de Finanzas trae los dos. Desde Profesional, un
  `supplier` no vacío tiene que ser un proveedor activo de Finanzas (sin importar mayúsculas ni
  tildes) por REST, importe y `/sync/`: si no, `400` en `errors.supplier` con "Elige un proveedor
  registrado en Finanzas.". Un valor que no cambia se acepta igual, así que un insumo anterior se
  sigue editando. Semilla no tiene catálogo y deja texto libre.
- Campos con valor por defecto con sentido: `Animal.health_status` (sano), `Crop.status` (activo, derivado del cierre),
  `Tool.condition` (bueno), `VaccineRecord.result` (pendiente), `Purchase.status` (pendiente),
  `Supplier.is_active` (activo).
- Vínculos opcionales por diseño: `ProductionBatch.crop` (solo lotes de cultivos), `responsible` de
  lotes, `PurchaseItem.supply` (se puede
  comprar algo que no es un insumo del inventario; entonces `description` es obligatoria),
  `LossRecord.animal`/`batch`/`supply` (una pérdida apunta a uno o a ninguno).
- Condicionales: `ProductionBatch.supplies_used` (un lote puede no consumir insumos),
  `VaccineRecord.supply_used`/`quantity_used` (par que solo va si el tratamiento gasta un insumo) y
  los campos de salida del animal (`exit_reason`, `sale_value`, `exited_at`).
- `Animal.breed` ya era obligatorio (en "Otro" es texto libre, pero se pide).

En un importe, una fila sin el campo falla con el archivo entero (`400`, `errors[]`) y un mensaje
legible; en `/sync/` el alta va a `rejected` con `errors.<campo>`.

### Cantidades con decimales

Toda cantidad de insumos y productos acepta decimales (`0.5`, `1.25`) con **hasta 3 decimales**, en
`DecimalField(max_digits=12, decimal_places=3)` (se salió de `10,2`/`12,2`; migración que conserva
los datos, el valor se sigue serializando como texto, ahora `"1.250"`):

| Campo | Precisión | Regla |
|-------|-----------|-------|
| `Supply.quantity`, `Supply.min_quantity` | 12,3 | `>= 0` |
| `StockMovement.cantidad`, `cantidad_anterior`, `cantidad_nueva` | 12,3 | solo lectura |
| `adjust-stock` `cantidad`, `decrease-stock` `quantity` | hasta 3 decimales | `> 0`; más decimales es `400` |
| `ProductionBatch.quantity` | 12,3 | |
| `ProductionBatch.supplies_used[].quantity` (JSON) | número con hasta 3 decimales | `> 0`; se lee como `Decimal` desde su texto, sin deriva de coma flotante |
| `VaccineRecord.quantity_used` | 12,3 | `>= 0.001` |
| `PurchaseItem.quantity` | 12,3 | `subtotal = quantity x unit_cost` a 2 decimales (medio hacia arriba) |
| `LossRecord.quantity` | 12,3 | |
| `VaccineRecord.dose` | 7,3 | hasta 3 decimales (migración `health 0013`) |
| `adjustment_id` / `quantity` / `quantity_base` en `/sync/` | 3 decimales | |

Quedan con 2 decimales a propósito: dinero (costos, precios, `subtotal`), `weight_kg`, `dose` (dosis
por animal, 7,3: admite hasta 3 decimales, p. ej. 0.125; más es `400` "Usa máximo 3 decimales.") y `area_hectares`. No hay un campo de "cantidad de animales" (cada animal es una
fila). El consumo de insumos de lotes y vacunas, la comprobación de stock insuficiente, `valor_inventario`
y el costo por lote usan `Decimal` de punta a punta; las respuestas de error numéricas
(`available`, `requested`) siguen saliendo como número JSON.

---

### Animals — `/api/v1/animals/`

All endpoints require auth. All results scoped to tenant. El listado acepta
`?facility=<uuid>` (ver [Filtro `?facility=`](#filtro-facilityuuid)).

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/animals/` | List all animals (supports filtering) |
| `POST` | `/animals/` | Create animal |
| `GET` | `/animals/{id}/` | Animal detail |
| `PUT`, `PATCH` | `/animals/{id}/` | Update animal |
| `DELETE` | `/animals/{id}/` | Soft-delete animal |
| `POST` | `/animals/import/` | Bulk import desde `records` (CSV leído por el cliente) o `file` `.xlsx` (admin only), mismo contrato que `/crops/import/`. La madre puede ir por código en `mother_code`: un animal ya registrado o una fila anterior del archivo (hembra, mismo tipo, nacida antes) |
| `POST` | `/animals/bulk-delete/` | Soft delete an `ids` list, acotado a las sedes permitidas del usuario (Admin) |
| `GET` | `/animals/{id}/health/` | Historial de vacunación del animal (ver abajo) |
| `GET` | `/animals/{id}/location-at/?date=YYYY-MM-DD` | Sede y ubicación del animal en esa fecha (hoy si falta): `{date, facility, location}` |

**Historial de ubicaciones (`AnimalLocation`).** Cada animal guarda dónde estuvo desde qué fecha
(`facility`, `location`, `since`). Se escribe solo: una entrada al crear el animal (desde
`acquired_at`, o `birth_date` si falta) y otra cada vez que cambian su sede o su ubicación, con fecha de
hoy, por REST, importe o `/sync/`. Antes de la primera entrada responde con la primera conocida. La
migración `animals 0017_animallocation` creó una entrada por animal con su ubicación actual. Los
eventos de salud lo leen para guardar dónde estaba el animal ese día.

**Animal fields:**
```json
{
  "id": "uuid",
  "code": "string",
  "name": "string",
  "type": "bovino|porcino|ovino|caprino|equino|avicola|otro",
  "breed": "string",
  "birth_date": "YYYY-MM-DD",
  "weight_kg": "decimal",
  "health_status": "sano|enfermo|en_tratamiento|cuarentena|fallecido",
  "location": "string",
  "facility": "uuid|null",
  "purchase_price": "decimal",
  "acquired_at": "YYYY-MM-DD",
  "exit_reason": "venta|muerte|otro|null",
  "sale_value": "decimal|null",
  "exited_at": "YYYY-MM-DD|null",
  "note": "string",
  "created_at": "ISO 8601",
  "version": 1
}
```

**Costo y fecha obligatorios al crear.** `purchase_price` (COP; `0` = sin costo, por ejemplo un
animal nacido en la finca) y `acquired_at` (fecha de adquisición: el mes en que el precio cuenta como
gasto "Compra de animales"; no futura ni anterior a `birth_date`) son obligatorios en un alta, por
REST, por importe y por `/sync/` (ver [Costos obligatorios al crear](#costos-obligatorios-al-crear)).
Un animal anterior sin `acquired_at` se lee y se edita sin mandarla, y no cuenta como gasto.

**Salida del hato.** Un animal vendido, muerto o dado de baja **no se borra**: se edita con
`PATCH /animals/{id}/` (o un update de `/sync/`) mandando juntos `exit_reason` (`venta` / `muerte` /
`otro`), `sale_value` y `exited_at`. Reglas: con una salida, `sale_value` (>= 0) y `exited_at` son
obligatorios; solo una `venta` puede tener `sale_value` > 0 (`muerte` y `otro` llevan `0`);
`exited_at` no es futura ni anterior a `acquired_at`; `muerte` deja además `health_status` en
`fallecido`. Todos los errores salen por campo (`errors.sale_value`, `errors.exited_at`,
`errors.exit_reason`). Mandar `exit_reason: null` revierte la salida y limpia los tres campos. Sin
salida los tres son `null`. El valor de venta cuenta como **ingreso** del mes de `exited_at`; el
animal deja de sumar al patrimonio (`valor_hato`). `DELETE` (y `deleted_at` en `/sync/`) sigue siendo
el borrado de un registro cargado por error y lo saca de todas las cifras, también de la venta: una
venta se registra como salida, no borrando. Los tres campos viajan también en el pull de `/sync/`.

`created_at` es de solo lectura (aditivo: ningún cliente lo mandaba antes).
`version` también (ver [`version` y conflictos](#version-y-conflictos)).
Un `code` duplicado en `POST`/`PUT`/`PATCH` responde `400`
(`{"code": "Ya existe un animal con este código en esta finca."}`), no `500`. El código es único
entre los animales vigentes del tenant: uno borrado (`DELETE`, borrado suave) libera su código, que
se puede volver a usar al crear, editar o importar.

**Filtros del listado:** `search` (código, nombre, raza, ubicación), `type`
(multivalor), `health_status` (multivalor), `location`, `breed`, `weight_min`,
`weight_max`, `price_min`, `price_max`, `birth_date_min`, `birth_date_max`,
`facility`, `exited=true|false` (solo los que ya salieron del hato / solo los que siguen),
`created_month=true` (creados este mes calendario), `new_month=true`
(alias del mismo filtro), `exclude_dead=true` (excluye `health_status=fallecido`),
`ordering`.

**`GET /animals/{id}/health/`.** Sin sede permitida ni borrado, el animal
responde `404`, no `500`. Devuelve:

```json
{
  "animal_id": "código del animal",
  "name": "string",
  "vaccinations": [
    { "vaccine": "string", "date_applied": "YYYY-MM-DD", "veterinarian": "string|null", "next_booster_date": "YYYY-MM-DD" }
  ],
  "upcoming_boosters": [ { "vaccine": "string", "days_until": 12 } ]
}
```

The vaccination history accepts `page` and `page_size` (default 50, maximum
500) and includes `count`, `next` and `previous`. `upcoming_boosters` contains
the upcoming boosters on the current page.

**`POST /animals/bulk-delete/`.** Body `{"ids": [...]}`. Un id fuera de las
sedes permitidas del usuario cuenta como no encontrado, igual que uno
inexistente o de otro tenant: `400` con la lista de ids que fallaron, todo o
nada (no borra un subconjunto). Solo Admin, igual que el `DELETE` individual: un
Operario recibe `403` (antes pasaba, porque la acción es un `POST`). Deja una
línea de auditoría por animal borrado, la misma que el `DELETE` individual, y
solo cuando el borrado de todos ya quedó guardado.

---


#### Especie, finalidad productiva y madre

`species` (texto; en aves `Gallina`, `Codorniz`...), `purposes` (lista de `leche`,
`huevos_consumo`, `huevos_fertiles`, `reproduccion`, `carne`, `fibra`; vacía = sin
marcar) y `mother` (uuid de una hembra del tenant nacida antes; el registro de
nacimiento). Deciden qué animales puede vincular un lote de producción. El listado filtra
por `?species=` y `?purpose=` (multivalor) y `?mother=` (código o nombre), y ordena por
`species` y `mother__code`. `exit_reason` admite `beneficio` (sale del hato y su carne es
un lote de producción).

### Crops — `/api/v1/crops/`

Registro de cultivos, con la misma forma que Animals: alcance por tenant, código
único por tenant, borrado suave y `?facility=<uuid>` en el listado (ver
[Filtro `?facility=`](#filtro-facilityuuid)). Disponible desde el plan Semilla.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/crops/` | List crops (supports filtering) |
| `POST` | `/crops/` | Create crop |
| `GET` | `/crops/{id}/` | Crop detail |
| `PUT`, `PATCH` | `/crops/{id}/` | Update crop |
| `DELETE` | `/crops/{id}/` | Soft-delete crop |
| `POST` | `/crops/import/` | Bulk import desde `records` o `file` `.xlsx` (admin only) |

Un `code` duplicado en `POST`/`PUT`/`PATCH` responde `400`
(`{"code": "Ya existe un cultivo con este código en esta finca."}`), no `500`. Como en Animales,
solo los cultivos vigentes reservan su código: uno borrado lo libera.

**Crop fields:**
```json
{
  "id": "uuid",
  "code": "string",
  "type": "cereales|leguminosas|hortalizas|frutales|raices|oleaginosas|bebidas|azucareros|forrajeros|fibra|aromaticas|ornamentales|otro",
  "name": "string",
  "variety": "string",
  "location": "string",
  "area_hectares": "decimal",
  "planting_date": "YYYY-MM-DD",
  "planting_cost": "decimal",
  "maintenance_cost": "decimal",
  "status": "activo|cosechado|perdido|otro",
  "close_reason": "cosecha_final|perdida_total|renovacion|otro|null",
  "closed_at": "YYYY-MM-DD|null",
  "loss_cause": "clima|plaga_enfermedad|otra|",
  "close_note": "string",
  "partial_losses": [{"date": "YYYY-MM-DD", "area_hectares": "decimal", "cause": "clima|plaga_enfermedad|otra", "note": "string"}],
  "facility": "uuid|null",
  "note": "string",
  "version": 1
}
```

**Cierre de ciclo.** Un cultivo que termina no se borra: se edita con `close_reason` y `closed_at`
(juntos; `closed_at` entre la siembra y hoy). `perdida_total` exige `loss_cause`, que ninguna otra
razón admite, y `otro` exige `close_note`. `close_reason: null` reabre el ciclo y limpia los cuatro
campos. `status` es de solo lectura y lo deriva el cierre (`activo` abierto, `cosecha_final` ->
`cosechado`, `perdida_total` -> `perdido`, `renovacion` y `otro` -> `otro`). `?closed=true|false`
filtra el listado. El cierre no mueve cifras: lo vendido sigue en los lotes ligados. Un lote de
producción con fecha posterior al `closed_at` de su cultivo se rechaza (`400` en `crop`).
`partial_losses` es la lista completa de pérdidas que no cierran el ciclo; su suma debe quedar por
debajo de `area_hectares`. La migración `crops 0007` cerró los cultivos que ya estaban en
`cosechado`, `perdido` u `otro` con la fecha de su última edición.

`type` es la categoría del cultivo y `name` el cultivo en texto libre ("Plátano", "Maíz amarillo");
`location` es la ubicación en texto libre ("Lote 3"). Etiquetas de `type`: Cereales, Leguminosas de
grano, Hortalizas, Frutales, Raíces y tubérculos, Oleaginosas, Cultivos para bebidas, Cultivos
azucareros, Forrajeros, Cultivos para fibra, Aromáticas y medicinales, Ornamentales, Otro. `name` y
`location` son obligatorios al crear; un cultivo anterior a las categorías se edita sin mandarlos
(la migración `crops 0005` pasó `platano` a `frutales`, `cacao` y `cafe` a `bebidas`, `maiz` a
`cereales` y puso el nombre a partir del tipo anterior; `location` quedó vacío y `code` no cambió).

`planting_cost` (costo de siembra: semilla y preparación) y `maintenance_cost` (costo del ciclo o
mantenimiento) son obligatorios al crear, `0` = sin costo (ver
[Costos obligatorios al crear](#costos-obligatorios-al-crear)). Suman como gasto "Cultivos" en el
mes de `planting_date`, completos, aunque el ciclo dure más. Un cultivo anterior los tiene en `null`.
La rentabilidad por cultivo está en `GET /finance/crop-profitability/`.

`version` es de solo lectura (ver [`version` y conflictos](#version-y-conflictos)).

**Filtros del listado:** `search`, `type` (multivalor), `status` (multivalor),
`facility`, `planting_date_min`, `planting_date_max`, `area_min`, `area_max`,
`ordering`.

**Import.** `POST /crops/import/` con `{"records": [...]}` (cada registro con la
forma de arriba) o un `.xlsx` en el campo `file` (ver
[Importación desde Excel](#importación-desde-excel-xlsx)); `facility` es obligatoria (en cada
fila o en la raíz del cuerpo, ver [Sede obligatoria](#sede-obligatoria)). Valida el archivo entero antes de escribir nada: si una fila
falla, no se crea ninguna y la respuesta es `400` con `error_rows` y el detalle
por campo. Mismo contrato que `POST /animals/import/`. La columna `type` acepta el valor o la
etiqueta de la categoría, sin distinguir mayúsculas ni tildes, y también las etiquetas anteriores
Plátano, Cacao, Maíz y Café, que se convierten en su categoría y, si la fila no trae `name`, le dan
ese nombre. En los errores, `name` se llama "Nombre" y `location` "Ubicación".

**Export.** La exportación pasa por el flujo de `/api/v1/exports/`, con
`module: "cultivos"`.

---

### Inventory — `/api/v1/inventory/`

Insumos y herramientas tienen un campo `facility`, obligatorio al crear (ver
[Sede obligatoria](#sede-obligatoria)), y sus listados aceptan
`?facility=<uuid>` (ver [Filtro `?facility=`](#filtro-facilityuuid)).

#### Supplies

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/supplies/` | List supplies |
| `POST` | `/inventory/supplies/` | Create supply |
| `GET` | `/inventory/supplies/{id}/` | Supply detail |
| `PUT`, `PATCH` | `/inventory/supplies/{id}/` | Update supply (`quantity` se ignora, ver abajo) |
| `DELETE` | `/inventory/supplies/{id}/` | Soft delete supply |
| `GET` | `/inventory/supplies/stats/?facility=<uuid>` | Quantities grouped by category, sin insumos borrados |
| `POST` | `/inventory/supplies/import/` | Bulk import from a `records` list or a `file` `.xlsx` (Admin) |
| `POST` | `/inventory/supplies/bulk-delete/` | Soft delete an `ids` list, acotado a las sedes permitidas (Admin) |
| `POST` | `/inventory/supplies/{id}/adjust-stock/` | Adjust stock: `tipo` = `entrada` or `salida` |
| `POST` | `/inventory/supplies/{id}/decrease-stock/` | Consume stock by `quantity` with a `reason` and optional `nota` |
| `POST` | `/inventory/supplies/{id}/sell/` | Registra venta: `quantity`, `unit_price`, `sale_date`, `customer` y `nota` opcionales |
| `GET` | `/inventory/supplies/{id}/movements/` | Paginated movement history for that supply |

**Supply fields:** `id`, `facility`, `code`, `name`, `category`, `quantity`,
`min_quantity`, `unit`, `supplier` (opcional), `last_purchase` (opcional), `unit_cost`, `nota`,
`content_per_unit` y `content_unit` (equivalencia de presentación, opcional y siempre en pareja: cuánto
de `content_unit` trae cada `unit`, `200` `ml` por `caja`; con ella una dosis en ml se descuenta de un
stock en cajas, ver Health), `is_low_stock` (solo lectura, `quantity < min_quantity`), `version` (solo
lectura, ver [`version` y conflictos](#version-y-conflictos)).

**Venta de insumos.** `POST /inventory/supplies/{id}/sell/` descuenta el stock y crea un
`StockMovement` de salida con motivo `Venta`. Requiere `quantity`, `unit_price` y `sale_date`; acepta
`customer` y `nota`. El movimiento expone además `sale_date`, `sale_unit_price`, `sale_total` y
`sale_customer` de solo lectura. Su total entra como ingreso de insumos en Finanzas.

**`unit_cost` es obligatorio al crear** (`0` = sin costo; ver
[Costos obligatorios al crear](#costos-obligatorios-al-crear)); un insumo anterior lo puede tener en
`null`. Comprar o cargar stock **no** es un gasto en Finanzas: el insumo es inventario (patrimonio)
y lo pagado sale de caja con cada pago de su compra. Es gasto lo que se **consume**: una salida sin
costo propio (`adjust-stock` `tipo=salida`, `decrease-stock`, un ajuste sin conexión) cuenta como
"insumos consumidos" al `unit_cost` actual del insumo, en el mes del movimiento; lo que consume un
lote va a su costo (`reason` "Producción registrada") y lo de una vacuna o tratamiento a salud
("Vacuna registrada"). Cada `StockMovement` expone `unit_cost` (solo lectura): el costo por unidad
pagado en una entrada, o `null` en el resto. Invertir (`reverse`) una entrada crea una salida con el
mismo `unit_cost`, que no es consumo.

**Stock bajo** es `quantity < min_quantity`, estricto: un insumo justo en su
mínimo no está bajo. Es el mismo criterio en `is_low_stock`, en los filtros
del listado, en el conteo `supplies_low_stock` del dashboard y en la
notificación `stock_low`, que ya no salta con el insumo justo en su mínimo (antes
usaba `<=`) ni con mínimo `0` y stock `0`. Filtros:
`low_stock=true` devuelve los de `is_low_stock` verdadero; `status` reparte
cada insumo en uno solo de `critico` (`quantity = 0`), `bajo` (con stock y
debajo del mínimo) y `ok` (con stock y en el mínimo o por encima). Antes
`status=bajo` incluía el insumo justo en su mínimo y `status=ok` lo excluía,
al revés que `is_low_stock`.

La notificación `stock_low` sale cuando el insumo **cruza** a stock bajo, no en
cada guardado mientras sigue bajo: estaba en su mínimo o por encima y queda
debajo, su mínimo sube por encima del stock que ya tiene, o nace ya bajo. Vale
para todo lo que mueve el stock: `PUT`/`PATCH`, `adjust-stock`, `decrease-stock`,
borrar o invertir un movimiento, un lote o una vacuna que lo consumen, `import/`
y el push de `/sync/`. Ver Notifications.

`quantity` solo se escribe al crear: ahí genera el movimiento
"Inventario inicial" (también en `import/`). Un `PUT`/`PATCH` que la incluya
la ignora en silencio, nunca la sobreescribe: el stock después de creado solo
se mueve con `adjust-stock`/`decrease-stock`, que dejan su `StockMovement`.

**`POST .../decrease-stock/`.** Body `{"quantity", "reason", "nota"?}`, con
`reason` uno de `vacuna_registrada`, `produccion_registrada`,
`ajuste_manual`. Stock insuficiente responde `400` con el Caso 3 del contrato
de errores (`available`, `requested`, `unit`). La respuesta `200` trae
`cantidad_nueva` y la `version` nueva del insumo; `adjust-stock` la trae dentro
de `supply`.

**`POST .../bulk-delete/`.** Un id fuera de las sedes permitidas del usuario
cuenta como no encontrado: `400` con la lista de ids que fallaron. Solo Admin,
igual que el `DELETE` individual: un Operario recibe `403` (antes pasaba,
porque la acción es un `POST`). Deja una línea de auditoría por insumo borrado,
la misma que el `DELETE` individual.

**`POST .../import/`.** Una fila que falla por un error inesperado sale en
`errors` como `{"row", "detail"}` con un mensaje genérico ("No se pudo importar
esta fila..."), el mismo que en `/inventory/tools/import/` y
`/production/batches/import/`. El texto de la excepción ya no se devuelve
(antes salía tal cual y podía nombrar tablas o columnas): queda solo en el log
del servidor.

#### Tools

Disponible desde el plan Profesional.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/tools/` | List tools |
| `POST` | `/inventory/tools/` | Create tool |
| `GET` | `/inventory/tools/{id}/` | Tool detail |
| `PUT`, `PATCH` | `/inventory/tools/{id}/` | Update tool |
| `DELETE` | `/inventory/tools/{id}/` | Soft delete tool |
| `POST` | `/inventory/tools/bulk-delete/` | Soft delete an `ids` list, acotado a las sedes permitidas (Admin, Professional or Enterprise); same contract as `supplies/bulk-delete/` |
| `POST` | `/inventory/tools/import/` | Bulk import from a `records` list or a `file` `.xlsx` (Admin, Professional or Enterprise) |
| `GET`, `POST` | `/inventory/tool-maintenances/` | Maintenance history (`?tool=<id>` for one tool), newest first |
| `PUT`, `PATCH`, `DELETE` | `/inventory/tool-maintenances/{id}/` | Edit or soft delete one maintenance (delete: Admin) |

**Tool fields:** `id`, `facility`, `code`, `name`, `condition`,
`last_maintenance`, `notes`, `purchase_cost`, `maintenance_cost`, `exit_reason` (`venta`, `baja` u
`otro`), `exited_at`, `sale_value` y `exit_note` (los costos son ambos
obligatorios al crear, `0` = sin costo, por REST, importe y `/sync/`; usados por Finanzas
para el patrimonio y el gasto de mantenimiento; ninguno puede ser negativo, ver
[Costos obligatorios al crear](#costos-obligatorios-al-crear)), `version` (solo lectura). El
importe (`records` o `.xlsx`) acepta y exige las columnas `purchase_cost` (Costo de compra) y
`maintenance_cost` (Costo mantenimiento).

Una salida requiere `exit_reason` y `exited_at`; si es `venta`, también `sale_value`. Una herramienta
vendida deja de contar en el valor de herramientas y su venta entra como ingreso en Finanzas.

**Historial de mantenimientos.** Cada `ToolMaintenance` (`tool`, `date`, `cost`, `notes`,
`created_by_name` y `created_at` de solo lectura, `version`) queda guardado: el gasto de herramientas
de Finanzas suma cada uno en el período de su `date`. Una herramienta nueva arranca su historial con
su `last_maintenance` y `maintenance_cost`; esos dos campos quedan como resumen del último
mantenimiento vigente y se mueven solos al crear, editar o borrar uno. Editar la fecha o el costo
de la herramienta corrige su último mantenimiento (no crea otro). Mismos permisos que
`/inventory/tools/` (Profesional+, Operario registra, solo Admin borra); `date` no puede ser
futura ni `cost` negativo. Viaja por `/sync/` como `tool_maintenances`.

**`POST /inventory/tools/import/`.** Los errores inesperados por fila se
devuelven igual que en `/inventory/supplies/import/`: mensaje genérico, sin el
texto de la excepción.

#### Stock movements

Cada entrada o salida de un insumo queda registrada como `StockMovement`.
Escribir (`PATCH`/`DELETE`/`reverse`) exige rol Operario o Admin; Readonly
solo lee. No hay `create`: un movimiento solo nace de `adjust-stock`,
`decrease-stock`, `reverse` o un insumo nuevo, así que `POST /inventory/movements/`
responde `405`.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/movements/?facility=<uuid>` | List movements (solo de insumos de esa sede) |
| `GET` | `/inventory/movements/{id}/` | Movement detail |
| `PATCH` | `/inventory/movements/{id}/` | Edit `nota` / `reason` only, never the amount |
| `DELETE` | `/inventory/movements/{id}/` | Undo the stock delta and drop the record |
| `POST` | `/inventory/movements/{id}/reverse/` | Create the opposite movement, keeping both |

**Movement fields:** `id`, `supply`, `supply_name`, `supply_code`,
`supply_unit`, `supply_quantity` (stock actual del insumo, no el de la fecha
del movimiento), `tipo`, `cantidad`, `cantidad_anterior`, `cantidad_nueva`,
`reason`, `nota`, `user_id`, `user_name`, `user_full_name`, `created_at`. Todo
de solo lectura salvo por `PATCH` (`nota`/`reason`).

`reverse` y `DELETE` no son lo mismo y no son intercambiables:

- `reverse` deja rastro. Crea un movimiento inverso (entrada → salida,
  salida → entrada) por la misma cantidad; el original sigue en el historial.
  Es lo correcto para corregir un movimiento ya contabilizado.
- `DELETE` borra el rastro. Revierte el delta sobre el stock y elimina el
  registro, como si el movimiento nunca hubiera existido. Es para el error de
  captura recién cometido.

Un Operario solo puede editar o eliminar dentro de los 10 minutos siguientes al
movimiento; un Admin no tiene esa ventana.

Ambos rechazan la operación si el stock resultante quedaría negativo, con
`400`. `reverse` responde con el Caso 3 del contrato de errores: `available`,
`requested` y `unit` al mismo nivel que `detail`, con `available` y
`requested` como números (antes salían como texto, `"5.0"`). `DELETE` solo
trae `detail`.

```json
{
  "detail": "Stock insuficiente para invertir: disponible 5.0 kg, se requieren 10.0 kg.",
  "available": 5.0,
  "requested": 10.0,
  "unit": "kg"
}
```

**`PATCH .../movements/{id}/`.** Acepta `nota` y `reason`; los dos son
opcionales y el que no viene se queda como está.

- `reason` debe ser uno de los cuatro motivos que asignan los demás caminos
  (`Inventario inicial`, `Ajuste manual`, `Vacuna registrada`,
  `Producción registrada`, tal cual, con mayúscula y tilde). Cualquier otro
  valor, incluidos el texto vacío y `null`, es `400`.
- `nota` debe ser un texto. El texto vacío es válido y la borra. `null`, un
  número, un booleano, una lista o un objeto son `400` (antes `null` respondía
  `500` y los demás se guardaban convertidos a texto).

El `400` es un error de campo y no aplica nada: ni el campo inválido ni el otro
que viniera en el mismo body. Si fallan los dos, salen los dos:

```json
{
  "detail": "Hay errores en los campos enviados. Revisa la información e intenta de nuevo.",
  "errors": {
    "reason": ["Razón inválida. Opciones: Inventario inicial, Ajuste manual, Vacuna registrada, Producción registrada."],
    "nota": ["La nota debe ser un texto."]
  }
}
```

El permiso de edición (dueño del movimiento y ventana de 10 minutos) se
comprueba antes que los valores.

---

### Production — `/api/v1/production/batches/`

Standard CRUD on production batches. El listado acepta `?facility=<uuid>` y el lote
tiene un campo `facility`, obligatorio al crear (ver [Sede obligatoria](#sede-obligatoria) y
[Filtro `?facility=`](#filtro-facilityuuid)).

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/production/batches/` | List batches |
| `POST` | `/production/batches/` | Create batch |
| `GET` | `/production/batches/{id}/` | Batch detail |
| `PUT`, `PATCH` | `/production/batches/{id}/` | Update batch (sin `responsible` para no-admin); el stock sigue a `supplies_used` |
| `DELETE` | `/production/batches/{id}/` | Soft-delete batch; devuelve a los insumos lo que tenía descontado |
| `POST` | `/production/batches/import/` | Bulk import desde `records` o `file` `.xlsx` (admin only) |
| `POST` | `/production/batches/bulk-delete/` | Soft delete an `ids` list, acotado a las sedes permitidas (Admin); devuelve el stock de cada lote |
| `POST` | `/production/batches/{id}/void/` | Anula un lote cargado por error (`{"reason"}`): devuelve sus insumos y lo deja `anulado` (Admin) |
| `GET`, `POST` | `/production/movements/` | Salidas y ajustes de existencias de los lotes (`?batch=<uuid>`) |
| `DELETE` | `/production/movements/{id}/` | Borra una salida o un ajuste; el saldo del lote vuelve (nunca por debajo de 0) |

**`POST .../bulk-delete/`.** Un id fuera de las sedes permitidas del usuario
cuenta como no encontrado: `400` con la lista de ids que fallaron, todo o nada.
Solo Admin, igual que el `DELETE` individual: un Operario recibe `403` (antes
pasaba, porque la acción es un `POST`). Deja una línea de auditoría por lote
borrado, la misma que el `DELETE` individual, y solo cuando el borrado de todos
ya quedó guardado. Cada lote devuelve su stock en esa misma transacción (ver
"Editar y borrar: el stock sigue al lote"): si uno falla, no se borra ninguno ni
se devuelve nada.

**`POST .../import/`.** Una fila que falla por un error inesperado sale en
`errors` como `{"row", "detail"}` con un mensaje genérico ("No se pudo importar
esta fila...", el mismo de los `import/` de inventario); el texto de la
excepción ya no se devuelve, queda solo en el log del servidor.

`batch_code` es de solo lectura: el servidor lo genera al guardar, con el
formato `PREFIJO-NNN` (`HUE-001`; prefijo por `product_type`, secuencial por
tenant y prefijo, sin reutilizar números de lotes borrados). Los códigos
anteriores (`LCH-2026-05-03-001`) se conservan. Enviarlo no tiene efecto.

#### Rama, tipo de producción y producto

`branch` (`pecuaria`/`agricola`) es la rama del lote; `product_type` el tipo de
producción, que fija el prefijo del ID; `product`, texto libre, lo que se obtuvo
dentro del tipo (`Huevo de gallina`). La rama sale del tipo; solo `otro` la toma del
cuerpo (o del ciclo: con `crop` es agrícola).

| Rama | `product_type` (prefijo) |
|---|---|
| `pecuaria` | `leche` (LEC), `huevos` (HUE), `carnes` (CAR), `apicolas` (API), `fibras` (FIB) |
| `agricola` | `cereales` (CER), `leguminosas` (LEG), `frutas` (FRU), `hortalizas` (HOR), `raices` (RAI), `cafe_cacao` (CAF), `oleaginosas` (OLE), `azucareros` (AZU), `forrajes` (FOR) |
| las dos | `otro` (OTR) |

Los tipos anteriores se siguen aceptando al escribir (un cliente offline puede
empujar un lote viejo) y se guardan como el nuevo: `huevo`→`huevos`, `carne`→`carnes`,
`queso`→`leche` (producto Queso), `miel`→`apicolas` (Miel), `lana`→`fibras` (Lana),
`cafe`→`cafe_cacao`, `cultivo`→`otro` agrícola. La migración `production.0012` hizo lo
mismo con los lotes guardados.

#### Origen del lote

Al crear, y al cambiar el origen, el producto, la ubicación o la fecha de un lote que
ya tiene origen (`production.services.validate_batch_origin`):

- **Pecuaria:** `animals` (lista de uuid) con al menos un animal, salvo `apicolas`.
  Cada animal tiene que ser compatible con el producto (tipo, especie, sexo y una
  finalidad productiva que sirva; un animal sin finalidades marcadas no se excluye),
  haber estado en el hato y en la sede y la `location` del lote en la fecha del lote
  (`Animal.location_on`). La carne sale de un animal dado de baja por `beneficio`.
  `location` es obligatoria.
- **Agrícola:** `crop` obligatorio, de la sede del lote, de una categoría que da ese
  tipo, sembrado antes de la fecha y sin cerrar antes. El lote toma la sede y la
  `location` del ciclo. `area_hectares` es el **área cosechada** y no supera la
  sembrada del ciclo.

Un ciclo alimenta varios lotes. Los lotes guardados antes del origen se editan sin él.

#### Existencias: estado, salidas, ajustes y anulación

`status` es de solo lectura: `disponible`, `agotado` (cuando `available_quantity`, la
cantidad menos sus ventas y salidas más sus ajustes, llega a 0) o `anulado`. Lo
recalcula cada salida, ajuste o venta (`production.services.refresh_batch_status`).

`POST /production/movements/` con `kind`:

- `salida`: `reason` `consumo_interno`, `perdida`, `donacion` u `otro` (con
  `reason_detail`), `quantity` > 0 que no pase de lo que queda, `date` desde la del lote.
  Una venta no es una salida: es un `Sale` de Finanzas con el lote.
- `ajuste`: corrección de la cantidad, `quantity` con signo, `reason_detail` obligatorio;
  no puede dejar el saldo por debajo de 0. `reason` no se manda: el servidor guarda
  `reason: correccion`.

El saldo nunca queda por debajo de 0, por REST ni por `/sync/`:

- Borrar un ajuste positivo cuyas unidades ya usaron ventas o salidas responde `400` con
  el motivo en `detail` (en `/sync/`, el borrado vuelve en `rejected`). Primero se borra
  la venta o la salida. Borrar una salida o un ajuste negativo siempre se puede.
- Bajar `quantity` de un lote por debajo de lo ya vendido o sacado responde `400` en
  `errors.quantity`. Cambiar la cantidad recalcula `status`.

`POST .../{id}/void/` anula (`production.services.apply_batch_void`): borra sus ventas y
los gastos vinculados con sus pagos, devuelve los insumos consumidos (entradas "Producción
registrada"), borra sus salidas y deja `voided_at` y `void_reason`; el lote queda en el
historial y ya no se edita. Sin conexión, el cliente manda por `/sync/` un update del lote
con `voided_at` y `void_reason` (solo Admin): el push hace lo mismo y descarta el resto de
la copia; un lote creado y anulado sin conexión llega con `voided_at` y no consume nada.

#### Costo aplicado de los insumos

Al consumir, cada línea de `supplies_used` con `supply_id` guarda `unit_cost`, el costo
del insumo en ese momento, y el `StockMovement` de la salida lo guarda en
`applied_unit_cost` con el lote en `batch`. El costo del lote usa ese valor congelado:
si después cambia el costo del insumo, el lote conserva el suyo. Las líneas anteriores
se valoran al costo actual del insumo.

**`supplies_used`** acepta líneas `{"supply_id": "uuid", "quantity": n, ...}`.
Cada `supply_id` con stock vivo en una sede permitida descuenta del insumo y
deja su `StockMovement` con razón "Producción registrada"; un insumo
inexistente, borrado, de otra sede o sin stock suficiente es `400` y no crea
el lote (todo o nada). La respuesta de `POST` incluye `insumos_descuentos`
con el detalle de lo descontado.

El stock se valida agrupado por insumo antes de guardar: la suma de todas
sus líneas contra el disponible, no cada línea por separado, así que un
mismo insumo repetido en dos líneas se rechaza si su suma no cabe aunque cada
línea quepa sola. Sin stock para el total, el `400` sale con el Caso 3 del
contrato de errores visto arriba ("Insumos insuficientes en lote de
producción"): `detail` más `insufficient_supplies`, con `available` y
`requested` (la suma agrupada) como números.

El stock se vuelve a comprobar al descontar, con la fila del insumo
bloqueada. Si otro movimiento concurrente lo deja corto justo entre la
validación y el descuento, el `400` usa la otra forma del Caso 3: `detail`
más `available`, `requested` y `unit` al mismo nivel (un solo insumo, no una
lista), la misma que usa el reverso de un movimiento de inventario.

#### Editar y borrar: el stock sigue al lote

El servidor es el dueño del efecto de un lote sobre el stock durante toda su
vida. El cliente no ajusta insumos después de editar o borrar un lote: si lo
hace, el movimiento queda contado dos veces.

**`PUT`/`PATCH` con `supplies_used`.** Se compara, insumo por insumo, lo que el
lote tenía guardado con lo que llega (las líneas con `supply_id`, sumadas por
insumo como en el alta) y se mueve solo la diferencia, en la misma transacción
que el guardado:

| Cambio en el insumo | Stock | `StockMovement` |
|---|---|---|
| Sube, o entra al lote | se descuenta la diferencia | salida "Producción registrada", nota `Lote <batch_code>` (el mismo del alta) |
| Baja, o sale del lote | se devuelve la diferencia | entrada "Producción registrada", nota `Devolución por edición del lote <batch_code>` |
| Igual | nada | ninguno |

- Un update sin `supplies_used` no toca el stock. Uno que la manda igual a la
  guardada tampoco, así que repetir la misma escritura no mueve nada.
- La diferencia se calcula contra la fila del lote bloqueada, no contra la copia
  que leyó el cliente: de dos ediciones simultáneas, la segunda parte de lo que
  dejó la primera. Editar un lote que otro acaba de borrar es `404`.
- Descontar de más exige lo mismo que el alta: el insumo vivo y en una sede
  permitida para el usuario. Si no, `400` con `errors.supplies_used`.
- Sin stock para lo que se pide de más, `400` con el Caso 3 del alta: `detail`
  más `insufficient_supplies`. Aquí `requested` es **lo que falta por
  descontar** (lo nuevo menos lo que el lote ya tenía), que es lo que se compara
  con `available`. Se valida con los insumos bloqueados, así que no hay segunda
  forma del error.
- Con cualquiera de esos `400` no cambia nada: ni el lote, ni su `version`, ni
  el stock de ningún insumo, tampoco el de los que la misma edición devolvía.
- Devolver nunca falla y no depende de la sede del insumo: deshace un consumo
  del propio lote, que el usuario sí puede editar. A un insumo borrado no se le
  devuelve nada ni queda movimiento (igual que al borrar una vacuna): quitar su
  línea del lote se acepta y ya.
- Una línea sin `supply_id` (texto libre, o de un lote anterior al vínculo con
  el inventario) nunca movió stock y no cuenta en la comparación. Vincularla a
  un insumo en una edición es, para el stock, agregar ese insumo: se descuenta
  entera.

**`DELETE` y `bulk-delete`.** Devuelven a cada insumo todo lo que el lote tiene
descontado en ese momento (lo que dejó la última edición), con una entrada
"Producción registrada" y la nota `Devolución por borrado del lote
<batch_code>`, en la misma transacción que el borrado. Un segundo `DELETE` del
mismo lote es `404` y no devuelve otra vez.

Los movimientos de devolución no llevan `unit_cost`, como el consumo: no son
gasto ni ingreso en Finanzas (lo que el lote consume es su costo, que llega al
resultado al venderse). El insumo sube `updated_at`, así que el pull de `/sync/` entrega el
stock nuevo, y no sube `version`, igual que con el consumo del alta. El costo
del lote (`/finance/batch-costs/`) se recalcula al guardar y sigue a los
insumos editados.

No existe restaurar un lote borrado, por REST ni por `/sync/`: un borrado es
definitivo y su devolución también.

#### Filtro `?category_group=ganaderia|cultivos`

Corta el listado por rama: `ganaderia` es `branch=pecuaria` y `cultivos` es
`branch=agricola`. Un lote `otro` sale en la rama que tiene guardada. Sin el
parámetro se devuelve el consolidado, que es el comportamiento de siempre. Se
combina con `product_type`: el filtro más estrecho manda.

#### Campo `crop`

El lote acepta un `crop` opcional (uuid de `/crops/`) para trazar de qué cultivo
salió. Es obligatorio en la rama agrícola y no se admite en la pecuaria (ver
"Origen del lote").

#### Costo y precio obligatorios al crear

`cost` (COP, costo **adicional** del lote: mano de obra, transporte...; **sin** los insumos, que ya
se gastaron al entrar al stock) y `sale_price` (COP por unidad) son obligatorios al crear un lote,
por REST, por `POST /production/batches/import/` (`records` o `.xlsx`, columnas `cost` y
`sale_price`) y por `/sync/`. `0` es válido: `cost: 0` = sin costo adicional, `sale_price: 0` =
autoconsumo o sin venta. Ver [Costos obligatorios al crear](#costos-obligatorios-al-crear). Un lote
anterior con `null` se sigue editando sin mandarlos. `hours_worked` es solo informativo: no se
convierte en dinero (no hay tarifa por hora).

**Costo por lote (`/finance/batch-costs/`).** `other_cost` = el `cost` del lote, `supplies_cost` =
insumos consumidos (`supplies_used` x el `unit_cost` congelado de cada línea, o el del insumo en
líneas anteriores), `total_cost` = la suma (más
`labor_cost` y `health_cost`, hoy en 0), `revenue` = `quantity x sale_price`, `margin` = `revenue -
total_cost`. El P&L (`gastos.produccion`) suma el `cost` de los lotes del mes: la misma base que
`other_cost`; los insumos del lote se gastaron al entrar al stock, así que el P&L no los vuelve a
contar.

---

### Health — `/api/v1/health/vaccines/`

**Nota:** `/api/v1/health/` (sin recurso) es el liveness probe, no este
módulo; ver [Utility](#utility) más abajo.

Historial sanitario sobre `VaccineRecord`: cada fila es un **evento de salud** con
`event_type` obligatorio (`vacunacion`, `tratamiento`, `revision`, `cambio_estado`). El
modelo y la ruta conservan el nombre histórico. El listado acepta `?facility=<uuid>`,
acotado por la sede actual del animal (`animal__facility`, ver
[Filtro `?facility=`](#filtro-facilityuuid)); la sede guardada en el evento (`facility`)
es la del día del evento y no se usa para ese filtro.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health/vaccines/` | List vaccine records |
| `POST` | `/health/vaccines/` | Create vaccine record |
| `GET` | `/health/vaccines/{id}/` | Vaccine detail |
| `PUT`, `PATCH` | `/health/vaccines/{id}/` | Update vaccine record (sin `responsible` para no-admin) |
| `DELETE` | `/health/vaccines/{id}/` | Soft-delete vaccine record y devuelve lo descontado: el insumo y la dosis (Admin) |
| `GET` | `/health/vaccines/import-template/` | Plantilla CSV del import (admin) |
| `POST` | `/health/vaccines/import/` | Import de historiales sanitarios desde `records` o `file` `.xlsx` (admin) |

**Dos fechas, dos estados independientes.** Un registro describe (1) la dosis **ya aplicada**:
`applied_at` (nunca futura; hoy vale, comparada con la fecha local de Bogotá) y su resultado `result`
(`exitoso` / `reaccion`); y (2) la **próxima dosis**: `expires_at` (el nombre de la columna es histórico,
es la "próxima dosis") y su estado `next_dose_applied` (bool, por defecto `false`: ya se dio).
`result` solo describe la dosis aplicada y **ya no decide** nada sobre la próxima:

- `is_expired` (**vencida**) = `not next_dose_applied` y `expires_at < hoy`.
- `is_due_soon` (**por vencer**) = `not next_dose_applied` y `hoy <= expires_at <= hoy + 30 días`.
  El subconjunto "próximos 5 días" lo calcula el cliente a partir de `expires_at` (hoy..hoy+5).
- Una próxima dosis ya aplicada (`next_dose_applied: true`) se ignora, esté o no pasada su fecha.

**Filtros del listado:** `facility`, `expired=true` (vencidas), `due_soon=true` (por vencer en los
próximos 30 días), ambos con las reglas de arriba, sin mirar `result` y solo sobre animales
activos en el hato (`Animal.in_herd_q`); `animal_id`. El Panel (`vaccines_expired`,
`vaccines_due_soon`) y `upcoming_boosters` de `/animals/{id}/health/` siguen las mismas reglas.

**Vaccine record fields:** `id`, `code`, `event_type` (solo al crear), `dose`, `unit`, `animal`,
`vaccine_name` (vacuna o medicamento; vacío en revisión y cambio de estado), `applied_at`,
`facility` y `location` (dónde estaba el animal ese día, ver abajo), `applied_by` (usuario que la
administró, opcional), `batch_lot` (lote de la vacuna, opcional), `expires_at` (próxima dosis, **opcional**), `expires_time` (hora de la próxima dosis,
`HH:MM:SS` o `null`, opcional; vencida y por vencer siguen mirando solo `expires_at`), `next_dose_applied` (escribible, opcional,
`false` por defecto; en un CSV/Excel acepta `Sí`/`No`, sin importar mayúsculas ni tilde, y vacío es `No`),
`next_dose_applied_at` y `next_dose_record` (solo lectura: fecha real y registro que dio la próxima dosis),
`responsible` (usuario del tenant con cargo `position` "Veterinario", comparado sin espacios ni
mayúsculas; obligatorio al crear; si no lo es, 400 "El responsable debe tener el cargo Veterinario."
por REST, importe y `/sync/`; editar un registro anterior sin cambiar su responsable sigue guardando),
`hours_worked` (obligatorio al
crear, >= 0), `result`, `treatment_cost` (**costo extra**: mano de obra u otros gastos; obligatorio al
crear, `0` = sin costo), `supply_used`, `quantity_used`, `dose_supply` (insumo del producto, solo al
crear), `dose_quantity`, `dose_supply_unit`, `dose_unit_cost`, `dose_movement` (solo lectura: lo que se
descontó, en la unidad del stock, con el costo unitario de ese día y su `StockMovement`), `product_cost`
(solo lectura, `dose_quantity × dose_unit_cost`), `total_cost` (solo lectura, `treatment_cost +
product_cost`), `findings` (hallazgos de una revisión), `health_status_after` y `health_status_before`
(cambio de estado; el anterior es de solo lectura), `notes` (opcional, hasta 500 caracteres; también
columna `notes` del importe y la plantilla), `is_expired` (solo lectura), `is_due_soon` (solo lectura),
`version` (solo lectura).

**Obligatorios al crear por tipo** (además de `animal`, `event_type`, `applied_at`, `responsible`,
`hours_worked` y `treatment_cost`):
`vacunacion` y `tratamiento` piden `vaccine_name`, `dose`, `unit` y `result`; `revision` pide
`findings`; `cambio_estado` pide `health_status_after`, que no puede ser `fallecido` (la muerte va por
la baja del animal) ni el estado que el animal ya tiene. Un cambio de estado guarda el estado anterior
en `health_status_before` y cambia `health_status` del animal. Solo `vacunacion` y `tratamiento`
aceptan `dose_supply`.

**Sede y ubicación del evento.** Salen del historial de ubicaciones del animal (`AnimalLocation`,
ver Animals) en la fecha local de `applied_at` y se guardan en el evento: un traslado posterior (una
rotación de potrero) no las cambia. Vacías, el servidor las llena; enviadas, tienen que coincidir con
ese historial (así la ubicación pertenece a la sede), si no es `400` en `errors.facility` o
`errors.location`. La migración `0015_health_events` copió en los registros anteriores la sede y la
ubicación actuales de su animal.

**Descuento del producto (`dose_supply`).** La dosis se convierte a la unidad del stock del insumo
(`inventory.units.dose_to_stock`): igual unidad (`ml` y `cc` son la misma), la dosis tal cual; si no,
con la equivalencia del insumo (`content_per_unit` de `content_unit` por unidad, `1 caja = 200 ml`):
5 ml son 0,025 cajas. Se redondea a 3 decimales y nunca baja de 0,001. Sin equivalencia que sirva es
`400` en `errors.dose` y nada se crea. El `POST` descuenta el resultado con un `StockMovement`
"Vacuna registrada" y responde además `dose_decreased` (`supply_id`, `supply_name`,
`quantity_decreased`, `unit`, `remaining`). El push de `/sync/` hace lo mismo al crear.

**Próxima dosis aplicada.** Una `vacunacion` nueva da la próxima dosis pendiente de la misma vacuna
(sin importar mayúsculas) del animal: el registro anterior más reciente con `expires_at`, sin aplicar y
anterior a esta aplicación queda `next_dose_applied: true`, con `next_dose_applied_at` (la fecha real) y
`next_dose_record` (esta aplicación). Ambas dosis conservan su fila. El importe también enlaza.

**Reglas al crear (REST, importe y `/sync/`):** `applied_at` en el futuro es `400`
(`errors.applied_at`: "La fecha de aplicación no puede ser una fecha futura."). Si el animal salió del
hato (`exited_at`), `applied_at` posterior a ese día también es `400` (`errors.applied_at`, código
`after_animal_exit`); hasta el día de la salida vale, y un update que no cambia la fecha ni el animal no se
comprueba. `result` es obligatorio y
solo admite `exitoso` o `reaccion` (`errors.result`: "El resultado de una dosis aplicada es exitoso o
reacción adversa."): una dosis que aún no se aplicó no puede verse "exitosa", así que `pendiente` ya no
se acepta en un registro nuevo. `pendiente` sigue siendo legible, y editable sin cambiarlo, en los
registros anteriores. Las vacunas del `calculo` de la salud no usan `result`.

**La próxima dosis no puede ser anterior a la aplicación (REST, importe y `/sync/`).** `expires_at`
menor que el día de `applied_at` es `400` con `errors.expires_at`: "La fecha de la próxima dosis no
puede ser anterior a la fecha de aplicación." El mismo día vale. Se comparan fechas locales de Bogotá
(el día de `applied_at` es el de esa zona, no el de UTC). Solo se valida lo que cambia: en un
`PUT`/`PATCH`, o en un update que llega por `/sync/`, si ninguna de las dos fechas viene, o las que
vienen son las que el registro ya tiene (el formulario y el outbox reenvían el registro entero), no se
comprueba nada, así que un registro anterior que ya incumple la regla sigue editable; en cuanto una de
las dos cambia, el par tiene que quedar válido. En el importe el error sale en la fila, bajo
`expires_at` ("Campo 'Fecha de vencimiento': ...").

**Migración `0012_vaccinerecord_next_dose_applied` (confirmada por el dueño del producto):**
añade `next_dose_applied` y rellena `true` en los registros anteriores con `result = exitoso` y
`expires_at < hoy`, para que la pantalla no se llene de "vencidas" que con la regla anterior nunca
contaban (quedan como "aplicadas"); el resto queda en `false`. Es reversible: deshacerla elimina la
columna.

`applied_at` viaja en ISO 8601 con el offset real de la zona del proyecto
(`2026-09-20T08:30:00-05:00`), no `Z`: mostrarlo como UTC corría la hora 5
horas. `supply_used`/`quantity_used` solo se aceptan al crear: si el registro
ya existe, un `PUT`/`PATCH` que los incluya los ignora (de solo lectura), sin
mover el stock otra vez. `POST` con ambos descuenta el insumo indicado y deja
un `StockMovement` ("Vacuna registrada"); stock insuficiente es `400` con
`errors.quantity_used`, y el registro no se crea. El insumo tiene que estar vivo
y en una sede permitida del usuario (como el de un lote): uno borrado, de otra
sede o sin sede (para un usuario acotado) es `400` con `errors.supply_used`
("El insumo no existe en tu inventario."), también en el push de `/sync/`.
La respuesta del `POST` lo dice en `supply_decreased` (`supply_id`,
`supply_name`, `quantity_decreased`, `remaining`).

#### Descuento de la dosis

Además del descuento explícito (`supply_used` por `quantity_used`), crear un
registro descuenta la **dosis aplicada** (`dose`) del producto que corresponde.
En una vacunación se busca en el servidor un insumo de categoría `vacuna` cuyo
nombre sea el de la vacuna; en un tratamiento se usa el medicamento indicado o
se busca uno de categoría `medicamento` con el mismo nombre. Lo hace el servidor, en la misma
transacción del alta, por REST y por el push de `/sync/`
(`health.services.apply_health_event`). Antes lo hacía el navegador con un
`decrease-stock` aparte: no era atómico con el registro, se aplicaba aunque
`/sync/` rechazara el registro y nunca se devolvía al borrarlo. **El cliente ya
no ajusta ningún insumo por una vacunación.**

- **Qué insumo.** Uno vivo del tenant, de categoría `vacuna`, cuyo `name` es
  exactamente `vaccine_name` (sin normalizar mayúsculas ni espacios), entre los
  que el usuario puede descontar: un usuario acotado a unas sedes solo de esas
  sedes, nunca de un insumo sin sede (el mismo recorte de `supply_used`). Si
  coinciden varios gana el de la sede del animal; entre los que queden
  empatados, el de menor `code` y, a igual código, el de menor id. El stock no
  decide: si el elegido no alcanza, la dosis no se descuenta de otro.
- **Nunca dos veces el mismo insumo.** Si el que coincide es `supply_used`, solo
  vale el descuento explícito.
- **Sin stock no se bloquea la vacunación.** Si el insumo no alcanza para la
  dosis, el registro se guarda (`201`), no se descuenta nada por ella (nunca un
  descuento parcial) y la respuesta lo dice. `supply_used` sigue bloqueando con
  `400`, y entonces tampoco se descuenta la dosis.
- **Cantidad y unidad.** La dosis se convierte a la unidad del stock con
  `inventory.units.dose_to_stock`: usa la dosis tal cual si las unidades
  coinciden y `content_per_unit` cuando la presentación del insumo es distinta.
  Sin equivalencia válida, se rechaza el alta con `400` en `errors.dose`.
- **Movimiento.** Salida "Vacuna registrada" (la razón que dejaba el navegador),
  `unit_cost` en `null` (un consumo no es un gasto nuevo en Finanzas) y nota
  `Dosis del registro de vacuna <código> (<uuid>)`. Como el consumo de
  `supply_used`, mueve `updated_at` del insumo y no su `version`.
- **Selección del producto.** La vacunación resuelve el insumo en el servidor e
  ignora cualquier `dose_supply` enviado por el cliente. El tratamiento puede
  indicar un medicamento del mismo tenant y sede permitida, con el mismo nombre
  que el producto del evento. Una revisión o cambio de estado rechaza `dose_supply`.
- **Lo descontado queda en el registro:** `dose_supply`, `dose_quantity`,
  `dose_supply_unit`, `dose_unit_cost` y `dose_movement`, de solo lectura para
  para cambios posteriores del cliente y `null` cuando no se descontó nada. `dose_quantity_used` se
  conserva como dato compatible con registros y clientes anteriores. Los
  registros anteriores al cambio pueden tener esos campos en `null`.
- **Editar no mueve el stock.** Como `supply_used`/`quantity_used`, el descuento
  de la dosis se fija al crear: cambiar después `vaccine_name` o `dose` no
  descuenta ni devuelve nada, y `dose_supply`/`dose_quantity_used` siguen
  diciendo lo que se descontó. Para corregir el stock se ajusta el insumo.
- **El importe no descuenta la dosis** (`POST /health/vaccines/import/`), igual
  que no descuenta `supply_used`: es historia.

La respuesta del `POST` trae `dose_decreased` cuando algún insumo coincide con
la vacuna:

```json
{ "supply_id": "<uuid>", "supply_name": "Aftosa", "discounted": true,
  "quantity_decreased": 2.0, "remaining": 8.0, "unit": "ml" }
```

Con `discounted: false` trae el motivo en `reason`: `insufficient_stock` (con
`available`, `requested` y `unit`; el cliente avisa al usuario) o `same_supply`
(el insumo es el propio `supply_used`, ya descontado una vez; no hay nada que
avisar). Sin `dose_decreased`, ningún insumo coincidía y no se movió nada.

**Versiones distintas de cliente y servidor.** No hay bandera de compatibilidad.
Un front anterior al cambio (en caché) contra este backend descuenta la dosis
dos veces: el servidor al crear y el navegador con su `decrease-stock`; lo mismo
con lo que ese front dejó en su outbox (el registro y un ajuste de stock
relativo, que entra como "Ajuste manual"). El front nuevo contra un backend
anterior funciona, pero nadie descuenta la dosis: sin `dose_decreased` el
servidor no hizo nada y el cliente no lo hace en su lugar. Por eso los dos
repos se promueven juntos, el backend primero.

**`DELETE /health/vaccines/{id}/`** (Admin) responde `204` y, en la misma
transacción que el borrado suave, devuelve a cada insumo lo que el `POST`
descontó (`health.services.return_vaccine_stock`): `quantity_used` a
`supply_used` y `dose_quantity_used` a `dose_supply`. Cada devolución es una
entrada con un `StockMovement` de razón "Vacuna registrada" (la misma de la
salida, así el historial filtrado por esa razón da el consumo neto), sin
`unit_cost`, y nota `Devolución por borrado del registro de vacuna <código>
(<uuid>)` para `supply_used` y `Devolución de la dosis por borrado del registro
de vacuna <código> (<uuid>)` para la dosis (solo el uuid si el registro no tiene
código). Sube `version` y `updated_at` del insumo, como `reverse`. Casos sin
devolución (el registro se borra igual):

- el registro no descontó nada de ese insumo: sin `supply_used` o sin
  `quantity_used`, o sin `dose_supply` (ningún insumo coincidía, era el mismo
  `supply_used`, no había stock, o el registro es importado o anterior al campo);
- el insumo ya está borrado: ese stock salió del inventario con él.

En la misma transacción también devuelve `dose_quantity` a `dose_supply` (nota `Devolución por borrado
del evento de salud …`), deja otra vez pendiente la dosis que esta aplicación había dado y, en un
cambio de estado, devuelve al animal `health_status_before` si todavía tiene el estado que el evento
le puso. El push de `/sync/` deshace lo mismo.

Si el insumo cambió de `unit` después de la vacunación, se devuelve la misma
cantidad sin convertir: el sistema no convierte unidades y cambiar la unidad
tampoco convierte el stock. Un registro ya borrado responde `404`, también
si dos `DELETE` llegan a la vez: el stock se devuelve una sola vez. Solo se
devuelve lo que descontó el servidor: un descuento que el cliente hizo aparte
con `decrease-stock` no queda ligado al registro. Un borrado que llega por el
push de `/sync/` todavía no devuelve el stock.

#### Import de historiales sanitarios

`GET /health/vaccines/import-template/` devuelve un `text/csv` con la cabecera
esperada y una fila de ejemplo:

```
animal_code,event_type,vaccine_name,applied_at,facility_name,location,expires_at,dose,unit,result,next_dose_applied,responsible,treatment_cost,notes,batch_lot,findings,health_status_after
ANI-001,vacunacion,Aftosa,2025-03-14,,,2026-03-14,2,ml,exitoso,No,,25000,Sin novedad,L-2025-03,,
```

`event_type` vacío es `vacunacion` (también acepta `vacuna`, `vacunación`, `revisión`, `cambio de estado`).
`facility_name` (nombre de la sede) y `location` vacías se deducen del historial del animal; informadas,
se validan contra él. `responsible` es el id de un usuario del mismo tenant con cargo Veterinario; el
cliente web lo resuelve desde el nombre que trae la columna Veterinario de su plantilla.

`POST /health/vaccines/import/` recibe `{"records": [...]}` con esas columnas;
`treatment_cost` (Costo) es obligatorio en cada fila, `0` = sin costo. El
animal viaja por `animal_code`, no por uuid, porque es el identificador que ve
quien llena la plantilla; se resuelve contra los animales del tenant y un código
inexistente es un error de fila. Se acepta `animal` (uuid) para quien reimporte
un archivo exportado sin editar.

Validación en dos fases, igual que Animals: si una fila falla no se crea ninguna,
y la respuesta es `400` con `error_rows` y el detalle por campo.

El import **no descuenta insumos**: ese consumo ya ocurrió cuando se aplicó la
vacuna y moverlo hoy falsearía el inventario actual. Un registro con
`supply_used`, `quantity_used` o `dose_supply` se rechaza con un mensaje que lo dice.

---

### Notifications — `/api/v1/notifications/`

Las notificaciones las generan señales `post_save` / `post_delete` sobre los
modelos operativos. Cada una pertenece a un destinatario (`recipient`) dentro
del tenant: un usuario solo ve las suyas, salvo en el listado global.

**Destinatarios.** Un evento lo reciben los admin y operarios activos del tenant, y quien lo
hizo (su copia nace sin leer, como las demás, hasta que la abre). Si el evento habla de un registro con sede, solo lo reciben quienes
pueden ver esa sede, con la misma regla de los listados (`UserFacilityPermission`, ver
Facilities): los admin siempre, un operario sin sedes asignadas también, y un operario acotado
solo si la sede es una de las suyas. Un registro sin sede es del consolidado y no le llega a un
operario acotado. La copia del actor se conserva para el historial global. En su bandeja personal
(`/notifications/` y `/recent/`) se ocultan las notificaciones de las que él mismo es el actor,
salvo las de `_IMPORTANT_SELF_TYPES` (`notifications/views.py`: borrados, alertas, prueba, plan,
pagos, importación y exportación CSV, bienvenida y verificación), que siguen visibles.

- **Con sede:** animales, cultivos, insumos, herramientas, lotes, compras y pérdidas (su
  `facility`); las vacunas (la sede del animal); una sede (ella misma); y las alertas
  `animal_enfermo`, `stock_low`, `stock_critico`, `lote_sobrecosto`, `vacuna_hoy` y
  `vacuna_vencida`, en la app y por WhatsApp.
- **Del tenant (los reciben todos, como siempre):** usuarios (incluida la actualización de
  contraseña), proveedores, accesos a sedes,
  datos de la empresa, plan, tipo de operación, método de pago, pagos y los resúmenes de
  importación o exportación CSV (`csv_import_request`, `csv_export_completado`), que solo traen
  el módulo y el número de filas.

El recorte se aplica al crear la notificación: las que ya existían no cambian.

**Avisos de próxima dosis.** Dos jobs de `manage.py runscheduler` leen `VaccineRecord` (la próxima
dosis es `expires_at`; qué es vencida o por vencer lo decide la misma regla del listado y del Panel,
`health.services.get_filtered_vaccine_records`):

- `vacuna_hoy` (22:00): la próxima dosis cae mañana y no está aplicada. Un aviso por registro y por
  fecha de próxima dosis: correr el job dos veces no duplica, y una dosis reprogramada recibe su
  propio aviso la víspera de la fecha nueva.
- `vacuna_vencida` (00:01): la próxima dosis ya pasó y no está aplicada. Se repite **todos los días**
  mientras siga así, sin tope de antigüedad (decisión de la dueña del producto, 2026-11-12): un aviso
  por registro y por día. La política vive en un solo lugar,
  `notifications.services._vencidas_ya_avisadas`. Deja de avisar desde la corrida siguiente cuando la
  próxima dosis se marca como aplicada (`next_dose_applied`), se reprograma a hoy o después, se borra
  el registro o el animal sale del hato.

Ninguno avisa de un registro borrado, de un animal borrado ni de un animal que ya no está en el hato
(con salida registrada o `fallecido`, la regla de los animales activos del Panel: `Animal.in_herd_q`).
Los destinatarios siguen la sede del animal, como arriba. `referencia_id` es el id del registro y
`metadata` lleva las claves de la actividad de una vacunación: `model` (`vaccine_record`), `id`,
`vacuna`, `codigo`, `animal`, `animal_codigo` y `fecha_vencimiento` (la fecha de la próxima dosis por
la que se avisa). El tipo `dosis_completada` ya no lo emite nada (lo emitía el subsistema de
vacunación retirado); sigue siendo un valor válido de `type` por las filas anteriores.

**Stock bajo (`stock_low`): una alerta por cruce.** Se emite cuando un insumo pasa de
estar en su mínimo o por encima a estar debajo (`quantity < min_quantity`): porque bajó la
cantidad, porque subió el mínimo, o porque se creó ya bajo. Mientras siga bajo, guardarlo
otra vez (editarlo, ajustarlo, consumirlo) queda como una edición normal (`supply_updated`) y
no repite la alerta ni su aviso por WhatsApp; si se recupera y vuelve a caer, avisa de nuevo.
En una edición la alerta ocupa el lugar del `supply_updated` de ese guardado; un insumo creado
bajo deja las dos, `supply_created` y `stock_low`. El recordatorio periódico es `stock_critico`
(08:00, una vez al día por insumo que siga bajo). En un push de `/sync/`, que resume su actividad
(una entrada por modelo, verbo y sede), las alertas no se resumen: sale una por insumo que cruzó,
y ninguna de un registro que el push rechazó.

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/notifications/` | Yes | Tus notificaciones, no leídas primero. `count` es el número de no leídas |
| `GET` | `/notifications/?global=true` | Yes | Solo para Admin: la actividad de todo el tenant, un solo registro por evento (las copias de otros destinatarios con el mismo `event_id` no se repiten), `count` es el total. En otro rol el flag se ignora y responde igual que sin él |
| `GET` | `/notifications/recent/` | Yes | Last 10 activity events |
| `POST` | `/notifications/read/` | Yes | Marca varias como leídas |
| `GET` `PATCH` | `/notifications/preferences/` | Yes | Tus preferencias de aviso por WhatsApp y Web Push (ver abajo) |
| `POST` | `/notifications/webpush/subscribe/` | Yes | Registra la suscripción Web Push de este navegador o PWA y activa `webpush_enabled` (`201`) |
| `POST` | `/notifications/webpush/unsubscribe/` | Yes | Borra la suscripción de `endpoint` (o todas si no viene); sin ninguna, apaga `webpush_enabled` |
| `GET` `POST` | `/notifications/whatsapp/webhook/` | No | Webhook de Meta: reto de suscripción y estados de entrega (ver abajo) |
| `POST` | `/notifications/log-csv/` | Yes | Registra una exportación o importación CSV como actividad |
| `GET` | `/notifications/{id}/` | Yes | Detalle, con `metadata` enriquecida. Las de herramientas exigen plan Profesional o Enterprise |
| `PATCH` | `/notifications/{id}/` | Yes | Marca esa notificación como leída |
| `DELETE` | `/notifications/{id}/` | Yes | Elimina esa notificación |
| `GET` `PATCH` `DELETE` | `/notifications/{id}/mark-read/` | Yes | Misma vista que `/notifications/{id}/`: la ruta es un alias, no un endpoint aparte |

Notification lists accept `page` and `page_size`. `/notifications/` defaults to
50 entries and caps pages at 500; `count` retains its existing meaning, `total`
is the total number of matching entries, and `next` and `previous` link to pages.
`/notifications/recent/` defaults to and caps pages at 10 entries, retains its
existing `count` and `unread_count`, and also returns `next` and `previous`.

**`/notifications/preferences/`** (cualquier rol autenticado, siempre las propias). `GET` responde:

```json
{
  "whatsapp_available": true,
  "whatsapp_enabled": false,
  "whatsapp_categories": ["stock", "vaccines", "animal_health", "finance", "billing", "verification"],
  "whatsapp_consent_at": null,
  "whatsapp_active": false,
  "phone_masked": "+57 ******4567",
  "phone_valid": true,
  "webpush_available": true,
  "webpush_vapid_public_key": "<base64url>",
  "webpush_enabled": false,
  "webpush_categories": ["stock", "vaccines", "animal_health", "finance", "billing", "verification"],
  "webpush_subscriptions_count": 0,
  "webpush_active": false,
  "categories": [{"key": "stock", "label": "Stock bajo o crítico de insumos"}]
}
```

`PATCH` acepta `whatsapp_enabled` (bool) y `whatsapp_categories` (lista de claves de
`categories`), parciales. Activar WhatsApp es un opt-in explícito (por defecto apagado):
exige un rol que reciba notificaciones (admin u operario; si no, `400` en `whatsapp_enabled`)
y un teléfono válido `+<indicativo> <número>` en el perfil (si no, `400` con `errors.phone`), y
guarda `whatsapp_consent_at` y el número autorizado. Si luego cambias de teléfono, el envío se
detiene (`whatsapp_active: false`) hasta que vuelvas a activarlo. El teléfono nunca sale
completo, solo enmascarado. `whatsapp_available` dice si el servidor tiene WhatsApp configurado.

Salen por WhatsApp solo las alertas (no la actividad de crear, editar o eliminar), y solo a
quien recibe la notificación (una alerta de un registro con sede no sale a un operario que no
puede ver esa sede, ver Destinatarios), agrupadas en
`stock` (`stock_low`, `stock_critico`), `vaccines` (`vacuna_hoy`, `vacuna_vencida`),
`animal_health` (`animal_enfermo`), `finance` (`lote_sobrecosto`), `billing` (`trial_10_days`,
`trial_5_days`, `trial_expired`, `payment_declined`) y `verification` (`verification_approved`,
`verification_rejected`, solo a los admins), y nunca las copias leídas ni la
del propio autor. El envío usa plantillas aprobadas de Meta (`docs/DEPLOYMENT.md § WhatsApp
notifications`).

**Web Push (PWA instalada).** Las mismas alertas y categorías pueden salir como aviso del
navegador (`notifications/webpush.py`, tarea `send_webpush_notification`). `PATCH` de
`preferences/` acepta además `webpush_enabled` y `webpush_categories`, con las mismas reglas de
rol y categorías (no exige teléfono). `webpush/subscribe/` recibe la `PushSubscription` del
navegador (`endpoint` HTTPS y `keys.p256dh` / `keys.auth`; `400` en `endpoint` si no son
válidas, en `webpush_enabled` si el rol no recibe notificaciones) y responde las preferencias.
The endpoint host must match `WEBPUSH_ALLOWED_HOSTS` and resolve only to public addresses;
the backend checks it both when subscribing and when sending. Redirects are rejected.
`webpush_vapid_public_key` es la llave para `pushManager.subscribe` y llega vacía, como
`webpush_available: false`, sin `WEBPUSH_ENABLED` y las llaves VAPID (`docs/DEPLOYMENT.md`). Una
suscripción que el servicio de push da por perdida (`404`/`410`) se borra sola.

**Webhook de WhatsApp (`/notifications/whatsapp/webhook/`).** Público, para Meta. `GET` responde
en texto plano `hub.challenge` si `hub.verify_token` coincide con `WHATSAPP_WEBHOOK_VERIFY_TOKEN`
(si no, `403`). `POST` exige la firma `X-Hub-Signature-256` con `WHATSAPP_APP_SECRET` (`403` si
falla o falta el secreto) y avanza `Notification.whatsapp_status` por `wamid` sin retroceder
(`sent` -> `delivered` -> `read`; `failed` solo antes de `delivered`). Responde
`{"detail": "OK.", "updated": <n>}`.

`POST /notifications/read/` acepta una lista `ids` y marca solo esas. Si la
omites o va vacía, marca como leídas **todas** tus notificaciones pendientes:

```json
{ "ids": ["550e8400-e29b-41d4-a716-446655440000"] }
```

Responde `{"detail": "ok"}` en ambos casos. Es idempotente: las que ya estaban
leídas no se tocan ni cambian su `leida_at`.

**`GET /notifications/recent/`** responde
`{"results": [...máx. 10], "count": <len(results)>, "unread_count": <total de no leídas>}`.
`count` se conserva por compatibilidad (tamaño de la página, no el total); el
badge de no leídas debe leer `unread_count`.

**`POST /notifications/log-csv/`.** Body `{"action": "exportacion"|"importacion", "module", "row_count"}`;
para importaciones acepta además `created` y `updated` (enteros opcionales; si falta `row_count`
se toma `created + updated`). `module` uno de `animales`, `cultivos`, `insumos`, `herramientas`,
`produccion`, `salud`. Genera una notificación para los admins y operarios del tenant **y para
quien la hizo** (sin leer hasta que la abre); `action`, `module` o `row_count` inválidos son `400`. Si el propio
backend ya registró esa importación (`activity_logged: true`, ver abajo) en los últimos 2
minutos, responde `200 {"detail": "Actividad ya registrada."}` sin duplicarla.

#### Actividad registrada

Todo cambio queda registrado, también el que hace la propia usuaria (su copia nace sin leer,
como las demás). Antes el autor se excluía y quien trabajaba solo no veía nada. Las copias de un
mismo evento comparten `event_id` (interno, no se serializa). `metadata.model` dice de qué
modelo habla; las ediciones traen `metadata.cambios`.

- **Borrado suave**: eliminar un registro emite `*_deleted` (antes salía como `*_updated`).
- **Importaciones CSV o Excel** (`POST /animals/import/`, `/crops/import/`, `/health/vaccines/import/`):
  una sola entrada `csv_import_request` con `metadata = {"action": "importacion", "module",
  "row_count", "created", "updated", "source": "server"}` y la respuesta `SUCCESS` trae
  `activity_logged: true`. No se emiten las entradas fila por fila. Las importaciones de
  insumos, herramientas y producción las hace el cliente (outbox de `/sync/` o REST fila a
  fila): las registra `log-csv`, y el push de `/sync/` agrupa las filas.
- **`/sync/` (push)**: una entrada por modelo, verbo y sede; con varios registros es una agrupada
  (`metadata.agrupado: true`, `cantidad`, `items`, mismo `type` que la individual, p. ej.
  `animal_created` con "creó 4 animales: ..."). La sede es parte del grupo porque el resumen
  nombra los registros: un push con registros de dos sedes deja un resumen por sede, y cada uno
  llega solo a quien puede ver esa sede. Un registro rechazado no deja entrada.
- **Sin usuario** (comandos, admin interno, otro tenant) no se registra, salvo `plan_changed`
  y `payment_*`, que llegan por el webhook de Wompi o por la consulta periódica de cobros
  pendientes y avisan a los admins sin actor.
- Retención: 90 días (antes 30).

Tipos añadidos (además de los existentes, `Notification.Type`):

| Tipo | Cuándo |
|------|--------|
| `crop_created` / `crop_updated` / `crop_deleted` | Cultivos |
| `facility_created` / `facility_updated` / `facility_deleted` | Sedes |
| `facility_access_granted` / `facility_access_revoked` | Permisos usuario-sede |
| `user_created` / `user_updated` / `user_deleted` | Usuarios (rol, estado, datos; no el login) |
| `supplier_created` / `supplier_updated` / `supplier_deleted` | Proveedores |
| `purchase_created` / `purchase_updated` / `purchase_deleted` | Compras |
| `loss_created` / `loss_updated` / `loss_deleted` | Pérdidas |
| `company_updated` | Datos de la empresa (nombre legal, NIT, dirección) |
| `plan_changed` | Cambio de `Tenant.plan` (licencia, pago) |
| `operation_type_changed` | `PATCH /billing/status/` |
| `payment_method_updated` | Alta o cambio de tarjeta |
| `payment_approved` / `payment_declined` | Resultado de un pago (webhook de Wompi o consulta periódica) |

`csv_import_request` es la entrada de importación (cliente o backend); el resto de tipos
anteriores no cambia.

Las rutas de detalle solo resuelven notificaciones cuyo `recipient` eres tú
dentro de tu tenant. Cualquier otro id responde `404`, no `403`: no se revela
si la notificación existe para otro usuario.

**`GET /notifications/{id}/` de una herramienta** (`tool_created`,
`tool_updated`, `tool_deleted`, o cualquier notificación cuya `metadata.model`
sea `tool`) completa la `metadata` leyendo la herramienta viva, así que exige el
mismo plan que el módulo: en Semilla responde `403` con el cuerpo de
`module_not_available` (`code`, `current_plan`, `required_plan`,
`upgrade_url`; ver Caso 4), igual que `/inventory/tools/`. El `404` de una
notificación ajena va antes. Las notificaciones de los demás módulos no dependen
del plan. `PATCH` y `DELETE` siguen abiertos en cualquier plan, para poder marcar
como leída o quitar una notificación de herramienta que quedó de un plan
anterior; el listado (`/notifications/`, `/recent/`) las sigue incluyendo.

---

### Dashboard — `/api/v1/dashboard/`

Read-only aggregated metrics for the authenticated tenant. Acepta
`?facility=<uuid>` para acotar las métricas a una sede (ver
[Filtro `?facility=`](#filtro-facilityuuid)).

`vaccines_expired` y `vaccines_due_soon` usan el mismo criterio que los filtros
`expired=true` y `due_soon=true` de `GET /health/vaccines/`: una próxima dosis ya
aplicada (`next_dose_applied`) no cuenta en ninguna de las dos (`result` no decide), así que el número del panel
coincide con las filas del listado filtrado.

---

### Sync — `/api/v1/sync/`

Sincronización offline: el cliente sin conexión (`terracore-front`, Dexie)
lee y escribe diez modelos por aquí en vez de por sus rutas REST. El push
aplica **las mismas reglas** que el ViewSet correspondiente (rol, plan, sede
permitida, FK acotadas por tenant, validadores de campo del serializer REST):
no es una puerta trasera con permisos más flojos.

Modelos cubiertos, con su clave en el payload y en el orden en que el push los
aplica (lo que otros referencian va antes, así una sede, un cultivo o un proveedor
creados en el mismo outbox ya existen cuando el registro que los usa se valida):

| Clave | Modelo | Plan | Escribe | Borra | Sede (recorte) |
|---|---|---|---|---|---|
| `facilities` | Sede | todos | Admin | Admin | sin recorte (igual que `GET /facilities/`) |
| `animals` | Animal | todos | Admin/Operario | Admin | `facility` |
| `crops` | Cultivo | todos | Admin/Operario | Admin | `facility` |
| `supplies` | Insumo | todos | Admin/Operario | Admin | `facility` |
| `tools` | Herramienta | Profesional+ | Admin/Operario | Admin | `facility` |
| `tool_maintenances` | Mantenimiento de herramienta | Profesional+ | Admin/Operario | Admin | `tool__facility` |
| `suppliers` | Proveedor | Profesional+ | Admin/Operario | Admin | no tiene sede |
| `production_batches` | Lote | todos | Admin/Operario | Admin | `facility` |
| `vaccine_records` | Vacuna | todos | Admin/Operario | Admin | `animal__facility` |
| `purchases` | Compra (con `items`) | Profesional+ | Admin/Operario | Admin | `facility` |
| `losses` | Pérdida | Profesional+ | Admin/Operario | Admin | `facility` |

#### GET `/sync/`

Pull paginado: filas cambiadas desde `last_sync`, acotadas a tenant y a las
sedes permitidas del usuario (ver la columna "Sede" de la tabla de arriba:
`vaccine_records` por `animal__facility`, `suppliers` y `facilities` sin recorte, el
resto por `facility`). El admin ve todas las sedes.

**Query params:**

| Param | Descripción |
|---|---|
| `last_sync` | ISO 8601, con offset o `Z`, o sin zona (se asume UTC). Sin él, trae todo. |
| `models` | Claves separadas por coma (`animals,supplies`) para pedir solo esos modelos. Sin él, los diez. |
| `<clave>_cursor` | Cursor de paginación de una página anterior de ese modelo (ver abajo). |

**Response (200):**

```json
{
  "server_timestamp": "2026-09-25T19:40:00.000000+00:00",
  "facility_scope": null,
  "animals": [ { "...": "AnimalSerializer __all__" } ],
  "supplies": [ "..." ],
  "tools": [ "... (siempre [] en Semilla)" ],
  "production_batches": [ "..." ],
  "vaccine_records": [ { "...": "__all__ (incluye next_dose_applied) + is_expired, is_due_soon" } ],
  "facilities": [ "..." ],
  "crops": [ "..." ],
  "suppliers": [ "... (siempre [] en Semilla)" ],
  "purchases": [ { "...": "__all__ + items: [{id, supply, description, quantity, unit_cost, subtotal}]" } ],
  "losses": [ "... (siempre [] en Semilla y Profesional)" ]
}
```

A lo sumo 500 filas por modelo. Si un modelo tiene más, la respuesta agrega
`<clave>_has_more: true` y `<clave>_cursor: "<timestamp>|<uuid>"`: el cliente
repite el pull con ese cursor (y `models=<clave>` para no re-pedir los
modelos ya completos) hasta agotarlo. El cursor es la posición estable
`(updated_at, pk)`, no solo el timestamp, porque varias filas pueden
compartirlo. Un `<clave>_cursor` que no parsea a `timestamp|uuid` es `400`
(`{"detail": "El cursor de sincronización no es válido."}`).

Cada fila trae todos los campos del modelo (`fields = "__all__"`, incluidos
`tenant`, `version`, `deleted_at`), más `is_expired`/`is_due_soon` para
`vaccine_records`. Una fila con `deleted_at` no nulo es un borrado que el
cliente aplica localmente, no un registro vigente.

**Alcance por sede (`facility_scope`).** Con qué sedes se recortaron las filas de
esta respuesta: `null` si el usuario no está acotado (el admin nunca lo está), o la
lista ordenada de los ids de sus sedes, que puede ser `[]` (acotado y sin ninguna
sede: no recibe filas de los modelos con sede). Viene en todas las páginas, también
con `models`. Existe porque un cambio de acceso no toca ninguna fila y el pull
incremental no lo delata: al retirar una sede sus filas solo dejan de venir, y las
filas anteriores de una sede recién otorgada quedan detrás del `last_sync` del
dispositivo. El cliente guarda el alcance de su último pull y, cuando el que llega
es distinto (otorgar, retirar, borrar una sede, pasar a admin o dejar de serlo), pide
todo de nuevo sin `last_sync` y quita lo que ese pull completo ya no trae. Es solo
informativo: no cambia lo que el usuario puede leer ni escribir. Un cliente anterior
lo ignora, y uno nuevo contra un servidor que no lo envía se comporta como antes.

**Plan.** `tools`, `suppliers` y `purchases` son Profesional+ y `losses` es solo
Enterprise, con el mismo corte que sus rutas REST (`IsProfessionalOrEnterprise`,
`IsEnterprise`) y que el push. En un tenant que no los abre el pull no entrega
esas filas: la clave **sigue en la respuesta con `[]`**, sin `<clave>_has_more` ni
`<clave>_cursor` y sin error (el pull es de un dispositivo que sincroniza todos
los modelos y no falla por uno). Lo mismo si pide `models=tools` o manda un
`tools_cursor` de antes de bajar de plan; el resto de los modelos no cambia.
`facilities`, `crops` y los cinco primeros se entregan en todos los planes.

Al **subir** de plan (Semilla a Profesional/Enterprise, por activación de
licencia, el admin o cualquier `save()` del tenant que cambie `plan`) el
servidor mueve `updated_at` de las filas de los modelos que el plan nuevo abre
(herramientas, proveedores, compras, pérdidas) a ese momento, sin tocar `version`. El cliente guarda el `server_timestamp` de cada pull como su
`last_sync`, también el de los que trajeron `tools: []`; sin ese movimiento las
filas que ya existían quedarían detrás de su `last_sync` y solo
llegarían a un dispositivo nuevo. Con él, el pull siguiente de cualquier
dispositivo las entrega una vez. Un cambio de plan que no abre módulos nuevos
(Profesional a Enterprise, o una bajada) no mueve nada. Un cambio hecho con
`Tenant.objects.filter(...).update(plan=...)` no emite señales y no
re-entrega: usa `save()`.

#### `version` y conflictos

Los diez modelos con `SyncFieldsMixin` (`Animal`, `Crop`, `Facility`, `Supply`,
`Tool`, `ProductionBatch`, `VaccineRecord`, `Supplier`, `Purchase` y
`LossRecord`) llevan un entero `version` que nace en `1` y sube en 1 con cada
edición de la fila, entre por donde entre:

- un update aceptado por el push de `/sync/`;
- un `PUT`/`PATCH` por REST de cualquiera de los diez. Antes no la subía, así
  que un cliente offline con la copia de antes de esa edición la pisaba sin
  conflicto;
- las acciones REST que reescriben el stock de un insumo: `adjust-stock`,
  `decrease-stock`, `DELETE /inventory/movements/{id}/`,
  `POST /inventory/movements/{id}/reverse/` y `DELETE /health/vaccines/{id}/`
  (devuelve el insumo descontado), y el borrado de un `vaccine_records` por el
  push de `/sync/`, que devuelve lo mismo. También mueven `updated_at`, así
  que el pull entrega el stock nuevo, cosa que antes no pasaba;
- el borrado suave (`DELETE` y `bulk-delete`).

No la suben: la creación (nace en `1`); el descuento de insumos al crear un lote
o un registro de vacunación, por REST o por `/sync/`, porque es consecuencia de
crear otro registro y no una edición del insumo (sí mueve `updated_at` del
insumo, así que el pull entrega el stock descontado); lo que editar o borrar un
lote descuenta o devuelve a sus insumos, por la misma razón y con el mismo
efecto sobre `updated_at`; y el ajuste de stock relativo
que el push aplica sobre un registro con `version` vieja, que ya vuelve en
`conflicts`.

`version` es de solo lectura en REST: sale en las respuestas de los diez
serializers (listado, detalle, `POST`, `PUT`/`PATCH`, el `supply` de
`adjust-stock` y la raíz de `decrease-stock`) y se ignora si llega en el cuerpo.
El cliente guarda la `version` que le devuelve su propio update: con la de antes,
su siguiente edición offline de esa fila vuelve como conflicto. El incremento se
calcula en el propio `UPDATE` (`version + 1`), así que dos updates simultáneos
suman uno cada uno.

#### POST `/sync/`

Push del outbox: `{"<clave>": [<registro>, ...], ...}`. Cada registro es
`{"id": "uuid", "version": n, "deleted_at": "...", ...los campos que cambian}`;
`id` es obligatorio y debe ser un UUID válido: **lo genera el cliente** al crear
sin conexión y el servidor lo conserva, así el cliente edita o borra después sin
conocer ningún id del servidor. Reenviar el mismo push no duplica filas. Un cuerpo que no es un objeto
es `400` (`{"detail": "El cuerpo debe ser un objeto con una lista por modelo."}`).

**Push reenviado.** Si la respuesta de un push se pierde, el cliente conserva su
outbox y manda lo mismo otra vez. El servidor lo resuelve por `id`, registro por
registro:

- un alta cuyo `id` ya existe entra como update: se acepta, `version` sube a 2 y
  no se repite lo que el alta hizo una sola vez (el descuento de insumos de un
  lote o de una vacuna, el movimiento "Inventario inicial" de un insumo, las
  líneas de una compra, que conservan su `id`);
- la `quantity` del alta reenviada de un insumo no se vuelve a aplicar (ver
  "Clientes anteriores" abajo);
- un update ya aplicado vuelve en `conflicts` con la copia vigente, y un ajuste
  de stock relativo ya aplicado se reconoce por su `adjustment_id`;
- un borrado ya aplicado se acepta sin devolver stock otra vez.

**Response (200):**

```json
{
  "server_timestamp": "2026-09-25T19:40:05.000000+00:00",
  "accepted": ["<uuid>", "..."],
  "conflicts": [ { "...": "copia vigente del servidor, __all__" } ],
  "rejected": [
    {
      "model": "animals",
      "id": "<uuid>",
      "detail": "mensaje en español",
      "errors": { "campo": ["mensaje"] },
      "code": "plan_limit_reached",
      "record": { "...": "copia vigente del servidor, o null (ver abajo)" }
    }
  ],
  "reconciled": [
    {
      "model": "crops",
      "id": "<uuid>",
      "changes": { "code": { "sent": "CUL-001", "final": "CUL-002" } },
      "record": { "...": "copia del servidor ya con el valor final" }
    }
  ],
  "warnings": [
    {
      "model": "vaccine_records",
      "id": "<uuid>",
      "code": "dose_not_discounted",
      "detail": "La vacunación se registró, pero la dosis no se descontó de 'Aftosa': tienes 1 ml y la dosis usa 2 ml. Ajusta el stock en Insumos.",
      "dose_decreased": { "...": "el mismo bloque del create REST" }
    }
  ]
}
```

`code` solo aparece en rechazos con código estable (hoy `plan_limit_reached`).
`reconciled` es aditivo y casi siempre `[]`: lo que el servidor cambió en un alta
aceptada (ver "Códigos de cultivo"). `warnings` también es aditivo y casi siempre
`[]`: avisos de registros que **sí** están en `accepted`. Hoy solo
`dose_not_discounted`: la dosis de una vacunación creada por el push que no se
descontó por falta de stock (el `dose_decreased` con `insufficient_stock` del
create REST). `terracore-front` lo muestra en la bandeja de cambios rechazados.
Si la respuesta del push se pierde, el reenvío entra como update y no repite el
aviso.

Cada registro del outbox cae en una de tres listas:

- **`accepted`**: se creó, actualizó o borró (o, si llegó creado-y-borrado sin
  conexión, no había nada que hacer).
- **`conflicts`**: la versión del servidor es más nueva que `version` del
  cliente (o el registro ya fue borrado del lado servidor); el servidor gana
  y la fila trae su copia vigente para que el cliente reconcilie. También
  vuelve aquí un `supply` con `quantity` absoluta calculada sobre una copia
  que el servidor ya movió (ver "Clientes anteriores" abajo): el resto del
  update se guarda, la cantidad no, y la fila trae la copia vigente.
- **`rejected`**: el registro no pasó una regla. `errors` aparece si fue un
  error de validación de campo, o el contexto adicional de un error de
  negocio con la forma del Caso 3 (por ejemplo `insufficient_supplies` en
  `production_batches`); en ambos casos `detail` trae el mensaje legible.
  `record` es la copia vigente del servidor, para que el cliente pueda
  deshacer su cambio local, o `null` cuando el registro no existe para ese
  usuario: el id nunca existió, es de otro tenant, está fuera de sus sedes
  permitidas, o es de un modelo que el plan del tenant no abre (`tools` en
  Semilla, con cualquier motivo de rechazo), igual que el pull, que no lo
  entrega. Sin copia, `terracore-front` quita la fila local y, si era una
  edición o un borrado, pide un pull completo.

**Motivos de rechazo, además de los validadores de cada serializer REST:**

- Rol sin permiso de escritura (Readonly) o de borrado (no-Admin).
- `tools`, `suppliers`, `purchases` o `losses` en un tenant que no es Profesional/Enterprise
  (`"Este módulo no está disponible en tu plan."`).
- `facilities` por un rol que no es Admin (crear, editar o borrar), igual que
  `FacilityViewSet`.
- Crear una sede por encima del tope del plan (Semilla 1, Profesional 5): `detail` y
  `errors` llevan el mismo cuerpo que el 400 de `POST /facilities/` (`code:
  "plan_limit_reached"`, `resource`, `current_count`, `limit`, `plan`, `next_plan`,
  `upgrade_url`) y la entrada trae además `code` al nivel raíz. Cuentan las sedes
  creadas antes en el mismo push, y una sede borrada libera cupo.
- Crear sin `facility` (ausente o `null`) en `animals`, `crops`, `supplies`, `tools`,
  `production_batches`, `purchases` o `losses`: `detail` es el mensaje de
  [Sede obligatoria](#sede-obligatoria), `errors.facility` el mismo texto y la entrada trae
  `code: "facility_required"` al nivel raíz. Editar un registro que ya existía sin sede
  (el outbox reenvía el registro entero) sí se admite.
- Un `facility` (o, en `vaccine_records`, el del `animal`) fuera de las sedes
  permitidas del usuario. El admin no está acotado nunca.
- Un registro existente fuera de las sedes permitidas del usuario.
- Un `id` que ya existe en **otro tenant**: no se crea ni se revela de quién
  es (`"No se pudo guardar este registro."`).
- `responsible` distinto al que ya tenía el registro, para quien no es Admin
  (solo si el campo llega y cambia; reenviar el mismo valor no cuenta).
- Un id con formato inválido (no UUID).
- Un código/`batch_code` duplicado (`IntegrityError`), con el mismo mensaje
  que su endpoint REST.

`batch_code` no es escribible por sync, igual que por REST: el servidor lo
autogenera. `vaccine_records` descuenta el insumo (`supply_used`/
`quantity_used`) igual que el `create` REST, dentro de la misma transacción
que la creación del registro: sin stock, se rechaza y el registro tampoco se
crea. En esa misma transacción descuenta también la dosis del insumo `Vacuna`
que se llama como la vacuna, con las reglas de
[Descuento de la dosis](#descuento-de-la-dosis): nunca el mismo insumo dos
veces, y si no hay stock para la dosis el registro se acepta igual, no se
descuenta nada y el push lo dice en `warnings`. Un registro rechazado no mueve
ningún stock, y un alta reenviada entra como update y no descuenta otra vez.
`skip_dose_discount: true` (solo escritura, solo cuenta al crear por el push)
deja la dosis sin descontar: lo manda el importe de historiales hecho sin
conexión, cuyas filas entran como altas, para que haga lo mismo que el importe
REST. Un cliente anterior que importe sin conexión no lo manda y sus filas sí
descuentan la dosis. Borrarlo por el push devuelve a cada insumo lo descontado
(`supply_used` y la dosis), igual que
`DELETE /health/vaccines/{id}/` y en la misma transacción del borrado:
movimiento de entrada "Vacuna registrada" con una nota que nombra el registro,
y `version` del insumo sube. No devuelve nada de lo que el registro no descontó
(sin `supply_used` o sin `quantity_used`, sin `dose_supply`) ni a un insumo ya
borrado. Un
borrado repetido (o de un registro que ya se borró por REST) se acepta sin
devolver otra vez; uno con `version` vieja es un conflicto y no borra ni
devuelve. `production_batches` valida el stock de `supplies_used` agrupado por
insumo (la suma de todas sus líneas contra el disponible, no cada línea por
separado, para que un mismo insumo repetido en dos líneas no pase la
validación y falle al descontar la suma) y, si alcanza, descuenta cada línea
con `supply_id`, igual que el `create` REST. Sin stock para el total, el
registro se rechaza con la forma del Caso 3 del contrato de errores:
`detail` con el mensaje y `errors.insufficient_supplies` con la lista
agrupada (`supply_id`, `supply_name`, `available`, `requested`, este último
ya sumado).

Editar y borrar un `production_batches` por el push sigue la misma regla que
por REST (ver [Editar y borrar: el stock sigue al
lote](#editar-y-borrar-el-stock-sigue-al-lote)), en el savepoint del registro:

- Un update que trae `supplies_used` descuenta o devuelve la diferencia por
  insumo contra lo que el servidor tiene guardado, no contra lo que el
  dispositivo creía. Sin `supplies_used`, no mueve stock.
- Sin stock para lo que se pide de más, el registro vuelve en `rejected` con
  `detail` y `errors.insufficient_supplies` (`requested` = lo que falta por
  descontar); con un insumo que no se puede descontar (borrado, de otra sede,
  inexistente), con `errors.supplies_used`. En ambos casos `record` trae la
  copia del servidor y no cambia nada, ni lo que el mismo update devolvía.
- Un borrado devuelve todo lo que el lote tenía descontado. Uno repetido, o de
  un lote que ya se borró por REST, se acepta sin devolver otra vez.
- Un update o un borrado con `version` vieja es un conflicto: no guarda, no
  descuenta y no devuelve.
- Reenviar el mismo push no mueve el stock dos veces. Si llega con la `version`
  de antes es un conflicto; si llega con la vigente, lo guardado ya es lo que
  trae y la diferencia es cero. Lo mismo vale para un alta reenviada: el lote
  ya existe, entra como update y solo se mueve lo que cambió desde entonces.

Un `supply` que llega con `quantity`
en un `update` se traduce en un movimiento "Ajuste manual", porque
`SupplySerializer` ignora `quantity` en las actualizaciones; un `supply`
nuevo con `quantity > 0` deja su movimiento "Inventario inicial", igual que
por REST.

**Ajuste de stock offline de un `supply`.** El registro puede traer, además de
`quantity` (la cantidad nueva en el dispositivo):

- `quantity_base`: la cantidad que el dispositivo conocía antes de su primer
  ajuste sin conexión. El servidor aplica la diferencia real,
  `quantity - quantity_base`, sobre el stock que tiene **ahora**, y deja un
  movimiento por esa diferencia. Así dos dispositivos con el dato viejo suman
  sus ajustes en vez de pisarse. Un ajuste relativo se aplica aunque la
  `version` del registro sea vieja: los demás campos pierden contra el
  servidor (el registro vuelve en `conflicts`, ya con el stock ajustado), pero
  un ajuste relativo no choca con otro. Si deja el stock en negativo, el
  registro se rechaza con `errors.quantity` ("Stock insuficiente. Disponible: N.").
- `adjustment_id` (UUID, opcional): el id del `StockMovement` que deja el
  ajuste. Si ese movimiento ya existe para el mismo insumo, el push es un
  reintento y no se vuelve a sumar; si existe para otro insumo, se rechaza con
  `errors.adjustment_id`.

`quantity_base` o `adjustment_id` mal formados se rechazan con el error en su
campo. **Clientes anteriores** que no mandan `quantity_base` mandan `quantity`
absoluta (el movimiento es `quantity - stock actual`), y un registro con
`version` vieja es un conflicto que no mueve stock. El consumo de un insumo
(un lote o una vacuna que lo descuentan al crearse) mueve el stock y
`updated_at` sin subir `version`, así que esa comparación no lo ve: si el
registro trae `updated_at` (el de la copia que el cliente bajó; los clientes
anteriores mandan la fila entera) y el del servidor es más reciente, la
`quantity` absoluta **no se aplica**, el resto del update sí, y el registro
vuelve en `conflicts` con la copia vigente, sin movimiento de stock. Sin
`updated_at`, o con uno que no es una fecha ISO 8601, se aplica como siempre,
con una excepción: el alta reenviada de un insumo. Llega sin `quantity_base` ni
`updated_at` y con la cantidad con que el insumo nació; si esa `quantity` es la
de su movimiento "Inventario inicial", no es un ajuste: el stock no se toca, el
resto del registro se guarda y el `id` vuelve en `accepted`. Aplicarla como
absoluta devolvía el stock a la cantidad inicial con un "Ajuste manual" y
deshacía lo que un lote o una vacuna del primer intento ya habían descontado.

Alternativas descartadas: comparar `version` en vez de `updated_at` no sirve,
porque el consumo no la sube (subirla volvería conflicto toda edición offline
del insumo); aplicar la cantidad siempre y reconciliar tampoco, porque una
cantidad absoluta no dice qué diferencia quiso aplicar el usuario, y
reconstruir su base desde el historial de movimientos corrompería el stock sin
aviso si el historial está incompleto. El conflicto pierde un ajuste viejo que
el usuario puede repetir viendo el stock vigente; pisar el stock deshace el
consumo de otro sin que nadie lo note.

Un error inesperado (no una regla de negocio) no aparece en ninguna lista: el
cliente conserva el registro en el outbox y lo reintenta en el siguiente push.

#### Sedes, cultivos, proveedores, compras y pérdidas

Cada uno reutiliza el serializer de su ruta REST (mismos campos, validadores y FK
acotadas por tenant), así que un campo inválido vuelve en `errors.<campo>` con el
mismo mensaje. La lista de campos escribibles es la del serializer REST
(`FacilitySerializer`, `CropSerializer`, `SupplierSerializer`, `PurchaseSerializer`,
`LossRecordSerializer`); `version`, `tenant`, `created_by` y `recorded_by` los
fija el servidor. Ejemplos de push:

```json
{
  "facilities": [{ "id": "<uuid>", "name": "Finca Norte", "type": "farm", "address": "", "is_active": true }],
  "crops": [{ "id": "<uuid>", "code": "CUL-001", "type": "bebidas", "name": "Cacao", "variety": "CCN-51",
              "area_hectares": "2.50", "planting_date": "2025-03-01", "status": "activo",
              "facility": "<uuid de la sede>", "note": "" }],
  "suppliers": [{ "id": "<uuid>", "name": "Agro S.A.", "nit": "900123", "email": "a@agro.co", "is_active": true }],
  "purchases": [{ "id": "<uuid>", "supplier": "<uuid>", "facility": "<uuid o null>",
                  "date": "2026-09-30", "invoice_number": "F-1", "status": "pendiente", "notes": "",
                  "items": [{ "id": "<uuid>", "supply": "<uuid o null>", "description": "Sal",
                              "quantity": "2", "unit_cost": "10.00" }] }],
  "losses": [{ "id": "<uuid>", "cause": "clima", "description": "Granizada", "notes": "",
               "estimated_value": "150000.00", "occurred_at": "2026-09-30",
               "facility": null, "animal": null, "batch": null, "supply": null, "quantity": null }]
}
```

Un borrado es el mismo registro con `"deleted_at": "<fecha>"` y su `version`; solo
Admin borra. Borrar una sede, un cultivo o un proveedor es borrado suave, no toca
los registros que los usan.

**Compras (`purchases`).** `items` viaja anidado y es parte de la compra: no hay
clave `purchase_items`. El cliente genera el `id` de cada línea y el servidor lo
conserva (en REST se genera siempre). Al editar, `items` **reemplaza** todas las
líneas (las que no vengan se eliminan); sin `items` no se tocan. Cada línea exige
`quantity` y `unit_cost`; `subtotal` y `total_amount` los calcula el servidor. Un
`id` de línea que ya pertenece a otra compra o a otro tenant se rechaza con
`errors.items`. La compra no mueve el stock de los insumos: igual que
`POST /finance/purchases/`, `supply` solo referencia el insumo (el stock se
mueve con `adjust-stock`/movimientos). El pull devuelve `items` en cada compra,
con `id`, `supply`, `description`, `quantity`, `unit_cost` y `subtotal`. Un proveedor
creado sin conexión puede ir en el mismo push que su compra.

**Códigos de cultivo (`reconciled`).** El `code` de un cultivo es único entre los
cultivos vigentes del tenant (uno borrado libera el suyo). Dos dispositivos que crean cultivos sin conexión
eligen el mismo `CUL-001`: el servidor **no rechaza el alta**, asigna el siguiente
código libre con el mismo prefijo y ancho (el siguiente al más alto vigente;
`LOTE` sin número pasa a `LOTE-2`), acepta el registro y lo informa en `reconciled`
con `changes.code.{sent, final}` y la copia del servidor. El cliente reemplaza su
fila local por `record`. Solo ocurre al crear: una edición que deja el código
repetido se rechaza con `errors.code`. Si el cliente reenvía el alta original
(perdió la respuesta), el servidor la trata como una edición con el código viejo,
la rechaza por repetido y devuelve la copia vigente en `rejected[].record`, que
el cliente aplica igual.

---

### Finance — `/api/v1/finance/`

Módulo de Finanzas, vendido en los 3 planes con profundidad creciente. El gating
depende del endpoint. La escritura (POST/PUT/PATCH) exige rol Operario o Admin
(`IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly`); Readonly solo lee.

`summary/`, `summary/detail/`, `batch-costs/`, `purchases/`, `losses/`, `workers/`, `expenses/`,
`work-logs/`, `sales/`, `payments/` y `statements/` aceptan `?facility=<uuid>`.
`suppliers/` no, porque un proveedor es de la empresa y no de una sede (ver
[Filtro `?facility=`](#filtro-facilityuuid)).

**`facility` al escribir compras y pérdidas.** `POST`, `PUT` y `PATCH` de `purchases/` y
`losses/` validan la sede como el resto de los módulos con sede: debe ser del tenant, no estar
eliminada (salvo que la compra o pérdida ya la tuviera) y, para un usuario acotado por
`UserFacilityPermission`, una de sus sedes permitidas. Un usuario acotado no registra una
compra ni una pérdida contra una sede que no ve, ni mueve una suya a ella. El detalle de las
reglas y de los errores está en [Sedes](#sedes-apiv1facilities), sección "Escritura con
sede".

**Cómo se calcula cada valor del resumen.** `GET /finance/summary/` incluye `calculo`
(`{campo: {"label", "formula"}}`, solo los campos que el plan muestra) y `herramientas_aplica`
(`false` en Semilla: el plan no incluye Herramientas, `valor_herramientas` es `0.0` y no suma al
patrimonio). `GET /finance/statements/` añade `tools_applicable` y omite `tools_value` en Semilla.

Niveles de plan usados abajo:
- **Semilla+** = `IsSemillaOrAbove` (autoriza `semilla`, `profesional`, `enterprise`).
- **Profesional+** = `IsProfessionalOrEnterprise`.
- **Enterprise** = `IsEnterprise`.

| Method | Path | Auth | Plan | Description |
|--------|------|:----:|------|-------------|
| `GET` | `/finance/summary/` | Yes | Semilla+ | P&L del mes en curso o de `?start=&end=` (máx. 366 días), calculado on-demand (no persiste). El payload escala por plan (ver abajo) |
| `GET` | `/finance/summary/detail/?figure=` | Yes | Semilla+ | Los registros detrás de una cifra del resumen (ver abajo). Mismo período y alcance que `summary/` |
| `GET` | `/finance/statements/` | Yes | Semilla+ | Histórico de P&L (`FinancialStatement`). Al listar genera/actualiza el statement del mes en curso. Campos expuestos según plan |
| `GET` | `/finance/statements/{id}/` | Yes | Semilla+ | Detalle de un statement. `403` para un usuario acotado por sede y `400` si se le pasa `?facility=`, igual que el listado |
| `GET` | `/finance/statements/range/?start=&end=` | Yes | Semilla+ | P&L de un rango de fechas, al vuelo (nunca persiste). Mismas reglas que `/statements/` (ver abajo) |
| `GET` | `/finance/crop-profitability/` | Yes | Profesional+ | Rentabilidad por cultivo (ver abajo). Acepta `?facility=` |
| `GET` | `/finance/animal-profitability/` | Yes | Profesional+ | Rentabilidad de animales vendidos (ver abajo). Acepta `?facility=` |
| `GET` | `/finance/batch-costs/` | Yes | Profesional+ | Ranking de rentabilidad por lote (ordenado por `margin_pct` desc), con `quantity` y `unit_cost` (costo total por unidad producida) |
| `GET` | `/finance/batch-costs/{id}/` | Yes | Profesional+ | Detalle de costo/margen de un lote |
| `GET/POST` | `/finance/suppliers/` | Yes | Profesional+ | CRUD de proveedores |
| `GET/PATCH/DELETE` | `/finance/suppliers/{id}/` | Yes | Profesional+ | Detalle/edición/soft-delete de proveedor |
| `GET/POST` | `/finance/purchases/` | Yes | Profesional+ | CRUD de compras (con ítems anidados; `total_amount` se calcula de los ítems; `paid_amount` y `outstanding` de sus pagos) |
| `GET/PATCH/DELETE` | `/finance/purchases/{id}/` | Yes | Profesional+ | Detalle/edición/soft-delete de compra |
| `GET/POST` | `/finance/workers/` | Yes | Semilla+ | Un perfil de trabajador por cada usuario de TerraCore; `POST` configura el perfil existente; `pay_type` salario/jornal/contratista |
| `GET/PATCH/DELETE` | `/finance/workers/{id}/` | Yes | Semilla+ | Detalle/edición/soft-delete de trabajador |
| `GET/POST` | `/finance/expenses/` | Yes | Semilla+ | Gastos por categoría, con `paid_amount` y `outstanding` (ver abajo) |
| `GET/PATCH/DELETE` | `/finance/expenses/{id}/` | Yes | Semilla+ | Detalle/edición/soft-delete de gasto |
| `GET/POST` | `/finance/work-logs/` | Yes | Semilla+ | Horas de un trabajador en una actividad (solo registro, no suman costo) |
| `GET/PATCH/DELETE` | `/finance/work-logs/{id}/` | Yes | Semilla+ | Detalle/edición/soft-delete de horas |
| `GET/POST` | `/finance/sales/` | Yes | Semilla+ | Ventas a precio real; `total` = `quantity x unit_price`; `paid_amount` y `outstanding` |
| `GET/PATCH/DELETE` | `/finance/sales/{id}/` | Yes | Semilla+ | Detalle/edición/soft-delete de venta |
| `GET/POST` | `/finance/payments/` | Yes | Semilla+ | Cobros y pagos, parciales o totales. `?sale=`, `?expense=` o `?purchase=` listan los de un registro |
| `GET/PATCH/DELETE` | `/finance/payments/{id}/` | Yes | Semilla+ | Detalle/edición/soft-delete de pago |
| `GET/POST` | `/finance/losses/` | Yes | Profesional+ | CRUD de registro de pérdidas |
| `GET/PATCH/DELETE` | `/finance/losses/{id}/` | Yes | Profesional+ | Detalle/edición/soft-delete de pérdida |

Ningún registro con borrado suave cuenta en `summary/`, `statements/` ni en
`/dashboard/`: solo se suman filas vivas (`deleted_at__isnull=True`).

**Campos de `statements/` según plan.** Cada fila persistida guarda el
`plan_level` con que se generó. Al servirla, el nivel de detalle que se
expone es el **menor** entre ese `plan_level` y el plan actual del tenant: un
downgrade no le devuelve al tenant filas viejas con detalle que ya no tiene
contratado, y un upgrade no rellena con datos que nunca se calcularon (una
fila vieja de Semilla sigue sin el bloque Profesional/Enterprise aunque el
tenant ya esté en Enterprise).

Un `name` de proveedor duplicado en `POST`/`PUT`/`PATCH /finance/suppliers/`
responde `400` (`{"name": "..."}`), no `500`. El nombre es único por tenant solo
entre los proveedores **vigentes**: el de un proveedor eliminado (borrado suave) queda
libre y se puede reutilizar, igual que el de una sede eliminada.

**`mes` de `/finance/summary/`.** Texto para mostrar, en español y en minúscula
(`"septiembre 2026"`), y no depende del idioma del servidor. El mes en curso, y con
él `period_start`/`period_end`, se decide con la fecha de Colombia
(`America/Bogota`), no con la de UTC: entre las 19:00 y la medianoche de Bogotá
sigue siendo el mes anterior.

**Payload de `/finance/summary/` por plan** (cifras del mes en curso, o del período de
`?start=&end=`, en COP):
- **Todos los planes (Semilla incluido):** `ingresos_mes` (= `ingresos_produccion` +
  `ingresos_animales`), `ingresos_produccion` (las `Sale` del período, a su precio real; el
  `sale_price` de un lote es un estimado y no cuenta), `ingresos_animales` (valor de venta de los
  animales con `exited_at` en el período), `ingresos_insumos`, `ingresos_herramientas`,
  `ingresos_lotes_pecuarios`, `ingresos_lotes_agricolas`, `ingresos_detalle` (por producto de cada venta; suma la
  clave `animales`), `gastos_salud_mes`, `utilidad_estimada` (resultado = `ingresos_mes` -
  `gastos.total`), `valor_inventario`, `valor_herramientas`, `valor_hato`, `patrimonio_estimado`,
  el bloque `gastos`: `{"animales", "insumos", "salud", "cultivos", "produccion", "personal",
  "otros", "total"}`, `caja`: `{"cobros", "pagos", "neto"}` y `saldos`: `{"por_cobrar",
  "por_pagar"}`.
  - `animales`: `purchase_price` de los animales con `acquired_at` en el período.
  - `insumos`: insumos consumidos fuera de un lote o de un evento de salud, al costo unitario (ver
    Inventory). Comprar no es gasto.
  - `salud`: `total_cost` de los eventos de salud aplicados en el período (insumo consumido +
    `treatment_cost`).
  - `cultivos`: `planting_cost` + `maintenance_cost` de los cultivos con `planting_date` en el
    período, completos en ese mes.
  - `produccion`: costo de lo vendido, las unidades de cada venta de un lote x el costo por unidad
    del lote (insumos + `cost` + gastos ligados).
  - `personal` / `otros`: `Expense` sin lote con `date` en el período, de personal (salario,
    jornal, contratista) o del resto de categorías.
  - `caja.cobros`: `Payment` `cobro` del período + venta de animales; `caja.pagos`: `Payment`
    `pago` del período. No forman parte del resultado.
  - `saldos`: lo que falta cobrar de las ventas y pagar de los gastos y compras no canceladas, al
    último día del período.
- **Profesional:** el mismo bloque `gastos` + la clave `herramientas` (costo de cada
  mantenimiento de herramientas con fecha del período) + `perdidas` (suma de `LossRecord` del
  período; también entra en `gastos.total`).
- **Enterprise:** lo anterior + `costos_fijos` y `costos_variables`. `costos_fijos` = salarios + gastos
  generales + mantenimiento de herramientas del período; `costos_variables` = `gastos.total` -
  `costos_fijos` - `perdidas`. Los dos reparten el total, no se suman otra vez. `cost_structure` de
  la fila persistida trae `salarios`, `gastos_generales` y `mantenimiento_herramientas`.

`valor_hato` solo suma los animales que siguen en el hato: ni los vendidos o dados de baja
(`exit_reason`), ni los `fallecido`. `calculo` explica en español sencillo cada cifra, y para
`gastos.insumos` y `gastos.total` el texto depende del plan. Un animal sin `acquired_at` o un
movimiento de stock sin `unit_cost` (anteriores a esta regla) no cuentan como gasto.

**`GET /finance/statements/`.** Las filas persistidas añaden `animal_expenses`, `crop_expenses` y
`animal_sales` (Semilla+; `animal_sales` está incluido en `revenue_total`), `supply_expenses` y
`production_costs` (costo de lo vendido) en todos los planes, y `personnel_expenses`,
`other_expenses`, `cash_in`, `cash_out`, `receivable` y `payable`. Una fila de un mes anterior
generada antes de esta regla trae esas cifras en 0.

**`GET /finance/summary/detail/?figure=<cifra>`** (Semilla+, solo lectura): `figure` es `ventas`, `lotes_vendidos`,
`lotes_pecuarios_vendidos`, `lotes_agricolas_vendidos`, `animales_vendidos`, `insumos_vendidos`,
`herramientas_vendidas`, `costo_ventas`, `personal`, `otros_gastos`, `salud`, `cobros`, `pagos`, `por_cobrar`,
`por_pagar`, `herramientas` o `perdidas` (Profesional+); otra responde `400` y una
cifra fuera del plan, `403`. Acepta `?start=&end=` y `?facility=` como `summary/`. Respuesta:
`{figure, period_start, period_end, count, total, results: [{model, id, date, label, amount}]}`;
`model` es `sale`, `expense`, `purchase`, `payment`, `animal`, `health_event`, `tool` (una fila
por mantenimiento, con el id de la herramienta) o `loss`, y un `payment` trae
`parent_model` y `parent_id` del registro que salda.

Summary detail and crop and animal profitability accept `page` and `page_size`,
default to 50 results and cap pages at 500. `count` and summary detail `total`
cover all matching rows; `next` and `previous` identify adjacent pages.

**Ventas, gastos y pagos** (`sales/`, `expenses/`, `payments/`, Semilla+, sincronizados por
`/sync/`). Una `Sale` con `batch` no puede pasar de lo que el lote tiene disponible (su cantidad menos
sus ventas vivas: `400` en `errors.quantity`). Un `Expense` lleva `category` (`salario`, `jornal`,
`contratista`, `veterinario`, `diagnostico`, `transporte`, `hospitalizacion`, `general`),
`description`, `date`, `amount` (mayor que 0), el período que paga (`period_start`/`period_end`,
opcional) y vínculos opcionales a `worker`, `supplier`, `batch` y `health_events` (varios: el gasto
de una jornada se reparte entre sus eventos). Ligado a un lote, entra en su costo y no cuenta como
gasto del mes. Un `Payment` manda uno solo de `sale`, `expense` o `purchase` (`400` si no); su
`direction` (`cobro` en una venta, `pago` en lo demás) y su `facility` salen de ese registro, y
`amount` no puede pasar del saldo pendiente (`400` en `errors.amount`). Una compra cancelada no
admite pagos.

**Compras y su entrada de inventario.** Guardar una compra `recibida` o `pagada` deja una entrada de
stock por línea con `supply` (a su `unit_cost`, que pasa a ser el costo del insumo) y las líneas ya
no se pueden cambiar (`400` en `errors.items`; reenviar las mismas líneas, como hace `/sync/`, sí
se admite). Marcarla `pagada` registra el `Payment` de lo que faltaba, con fecha de hoy.

**Histórico consolidado y por sede.** `FinancialStatement.facility` dice de quién es cada fila:
`null` es el consolidado de la empresa y un id, el P&L de esa sede sola. Cada fila trae `facility`
(el id o `null`). Son dos historiales que nunca se mezclan en una respuesta:

- **Sin `?facility=`**: solo las filas consolidadas, como siempre. Al listar se genera o actualiza
  la consolidada del mes en curso y ninguna fila de sede.
- **Con `?facility=<uuid>`**: solo las filas de esa sede. Al listar se genera o actualiza la fila
  del mes en curso de esa sede (`update_or_create` por tenant, sede y período) y no se toca ni la
  consolidada ni la de otra sede. La sede se valida como en el resto
  (`400 {"detail": "Sede no encontrada."}` si no existe, es de otro tenant o está eliminada).
- **Desde cuándo hay histórico.** Los meses guardados antes de esta columna son el histórico
  consolidado y lo siguen siendo (no hubo migración de datos). El de una sede empieza el mes en que
  se lista por primera vez con `?facility=`; un mes anterior solo existe si se listó mientras era el
  mes en curso, la misma regla del consolidado.
- **Las sedes no tienen que sumar el consolidado.** Un registro sin sede solo cuenta en el
  consolidado, así que mientras haya datos sin asignar la suma de las filas por sede de un mes no
  da la fila consolidada. Las cifras de una sede son las de `/finance/summary/?facility=` para el
  mismo mes.
- **Quién lee qué.** Un usuario sin restricción de sedes (el admin siempre) lee el consolidado y
  el de cualquier sede. Un usuario acotado a sedes lee el histórico de cada una de las suyas y
  nunca el consolidado: sin `?facility=` recibe `403` ("El histórico consolidado es de toda la
  empresa y tu usuario está limitado a ciertas sedes. Usa ?facility= con una de tus sedes para ver
  su histórico.") y con una sede que no es suya, `403` ("No tienes acceso al histórico de esta
  sede. Usa ?facility= con una de tus sedes."). El permiso se comprueba antes de calcular o guardar
  nada, y la fila guardada se calcula con la sede entera a la vista, nunca recortada por los
  permisos de quien la pidió: es la misma fila para todos los que pueden ver esa sede.
- **Detalle (`/statements/{id}/`).** Con `?facility=` aplica el permiso de arriba y busca solo
  entre las filas de esa sede (`404` si la fila es del consolidado o de otra sede). Sin el
  parámetro, un usuario sin restricción lee por id cualquier fila del tenant y uno acotado solo las
  de sus sedes; para él cualquier otro id (el consolidado, otra sede o uno que no existe) responde
  el mismo `403` del listado. Las filas de una sede eliminada se conservan pero no se leen (`404`).

**`GET /finance/statements/range/?start=YYYY-MM-DD&end=YYYY-MM-DD`** (Semilla+, solo lectura): el P&L de
cualquier rango (semana, 3 o 6 meses, personalizado) con el mismo cálculo de `build_statement_data`;
no escribe nada. Misma regla que `/finance/statements/`: sin `?facility=` es el consolidado, que un
usuario acotado a sedes no recibe (`403`), y con `?facility=<uuid>` es el de esa sede, con la misma
validación y el mismo permiso que el listado; con o sin sede nunca persiste. Los campos que se ven dependen del plan,
igual que en las filas de ese listado. Respuesta `200`: la forma de una fila de `/statements/`
(`id`, `facility`, `period_start`, `period_end`, `period_type` = `"personalizado"`, `plan_level`, `revenue_total`,
`revenue_by_product`, `health_expenses`, `expenses_total`, `net_profit`, `inventory_value`,
`livestock_value`, `estimated_equity`, `animal_expenses`, `crop_expenses`, `animal_sales`,
`supply_expenses`, `production_costs` y, según plan, `tools_value`/`tool_expenses`/`tools_applicable`,
`fixed_costs`, `variable_costs`, `loss_total`, `cost_structure`; `is_closed` y `generated_at` vacíos)
más `equity_as_of: "today"`, `equity_note` y `calculo` (cómo se obtiene cada cifra, como en
`/summary/`). Ingresos, gastos y utilidad son los del rango; inventario, hato y herramientas
(patrimonio) son los de **hoy**, no los del último día del rango, y `equity_note` lo dice. Validación
(`400`, `detail` + `errors.<campo>`): `start`/`end` obligatorios ("Este campo es obligatorio (formato
YYYY-MM-DD)."), formato inválido ("Fecha inválida. Usa el formato YYYY-MM-DD."), `end < start`
("La fecha final no puede ser anterior a la inicial."), `end` mayor que hoy en Bogotá ("La fecha final no
puede ser futura."), más de 366 días contando ambos extremos ("El rango no puede pasar de 366 días.",
sale en `errors.end`). `/finance/crop-profitability/` no recibe rango: es de toda la vida del cultivo.

**`GET /finance/crop-profitability/`** (Profesional+; Semilla, también en prueba, recibe `403`, solo lectura, acepta `?facility=`):

```json
{
  "facility": "uuid|null",
  "count": 1,
  "results": [{
    "crop": "uuid", "code": "CUL-001", "type": "cereales", "name": "string", "variety": "string", "location": "string",
    "status": "activo",
    "planting_date": "YYYY-MM-DD", "area_hectares": 2.0, "facility": "uuid|null", "batches": 1,
    "ingresos": 2000000.0, "costo_siembra": 500000.0, "costo_mantenimiento": 200000.0,
    "costo_insumos": 3000.0, "costos_total": 703000.0, "utilidad": 1297000.0,
    "margen_pct": 64.85
  }],
  "calculo": "texto en español"
}
```

`ingresos` = las ventas registradas de los lotes vigentes que apuntan al cultivo (`crop`), de toda su
vida; `costos_total` = siembra + mantenimiento + insumos consumidos en esos lotes
(`supplies_used` x `unit_cost`, un costo asignado, no un gasto nuevo); `utilidad` = ingresos -
costos; `margen_pct` es `null` sin ingresos. Un costo `null` cuenta como 0. El `cost` de los lotes
no entra (es del lote). La rentabilidad por lote sigue en `/finance/batch-costs/` (Profesional+).

**`GET /finance/animal-profitability/`** (Profesional+, como la rentabilidad por cultivo y por lote, solo lectura, acepta `?facility=`): devuelve
solo animales con salida por venta. Cada fila trae `animal`, `code`, `name`, `type`, `breed`, fechas,
`facility`, `ingresos`, `costo_compra`, `costo_salud`, `costos_total`, `utilidad` y `margen_pct`.
La utilidad es el valor de venta menos la compra y el costo directo de sus eventos de salud: insumos
aplicados, costo extra del tratamiento y la parte proporcional de los gastos vinculados a esos eventos.
No incluye producción ni alimentación porque esos registros no se vinculan a un animal individual.

**Personal.** Cada usuario del tenant recibe automáticamente una ficha única de trabajador. La ficha
mantiene sincronizados nombre, documento, teléfono y estado del usuario; los datos operativos, como
sede, forma de pago, valor acordado y notas, se conservan en Personal. `POST /finance/workers/`
configura esa ficha existente y requiere un usuario activo del mismo tenant. Un `work-log` y un gasto
de categoría `salario`, `jornal` o `contratista` exigen un trabajador vinculado a esa cuenta y horas
positivas registradas por esa cuenta en Producción o Salud Animal de la misma sede. Estas reglas aplican
también al push de `/sync/`; los registros anteriores se mantienen legibles y no pierden sus campos al
editarse.

**Alerta automática (Profesional+):** al guardar un lote de producción, si su costo
supera el ingreso proyectado (`total_cost > quantity × sale_price`), se genera una
notificación `lote_sobrecosto` para los admin y los operarios que pueden ver la sede del lote
(ver Notifications, Destinatarios). No se re-notifica mientras el lote siga en rojo.

**Fuera de alcance (pendiente):** integración DIAN/NIIF, API de integraciones
externas y forecasting. La vista financiera por sede ya existe (`?facility=`
en `summary/`, `batch-costs/`, `purchases/` y `losses/`).

---

### Sedes (`/api/v1/facilities/`)

Ubicaciones físicas de la operación (finca/sala/corral) y asignación de acceso de
usuarios a sedes. Disponible en todos los planes. La **lectura** es para cualquier
usuario autenticado del tenant; la **escritura de sedes** exige rol Admin
(`IsAdminRole | IsSafeMethodOnly`) y la **gestión de permisos** exige rol Admin en
todas las operaciones (`IsAdminRole`).

| Method | Path | Auth | Rol | Description |
|--------|------|:----:|-----|-------------|
| `GET` | `/facilities/` | Yes | Cualquiera | Lista las sedes del tenant (excluye soft-deleted) |
| `POST` | `/facilities/` | Yes | Admin | Crea una sede. Valida el tope por plan (ver abajo) |
| `GET` | `/facilities/{id}/` | Yes | Cualquiera | Detalle de una sede |
| `PUT/PATCH` | `/facilities/{id}/` | Yes | Admin | Edita una sede |
| `DELETE` | `/facilities/{id}/` | Yes | Admin | Soft-delete de la sede; retira sus accesos por usuario (`UserFacilityPermission`) en la misma transacción |
| `GET` | `/facilities/permissions/` | Yes | Admin | Lista las asignaciones usuario↔sede del tenant |
| `POST` | `/facilities/permissions/` | Yes | Admin | Asigna acceso de un usuario a una sede (`user`, `facility`, `role` opcional) |
| `GET` | `/facilities/permissions/{id}/` | Yes | Admin | Detalle de una asignación |
| `DELETE` | `/facilities/permissions/{id}/` | Yes | Admin | Revoca el acceso (hard-delete). Si era la última sede del usuario, queda sin ninguna (ver abajo) |

**Tope de sedes por plan** (validado al crear, mismo formato de error que el límite de
usuarios): Semilla `1`, Profesional `5`, Enterprise sin límite (`FACILITY_LIMITS`
en `facilities/views.py`). No existe un plan `trial`: una prueba tiene el tope del
plan que está probando. Al superarlo,
`400` con `{"detail", "code": "plan_limit_reached", "resource": "facilities", "current_count",
"limit", "plan", "next_plan", "upgrade_url"}`. Las sedes con soft-delete no cuentan contra el
tope. Los topes viven en `core/plan_limits.py`.

**El admin ve todas las sedes.** `permitted_facility_ids(user)` devuelve `None` (sin restricción)
para el rol `admin`, tenga o no filas de `UserFacilityPermission`: ve y escribe en todas las
sedes del tenant, la recién creada incluida, y lee el histórico de finanzas. Asignar acceso a un
admin es `400` ("Los administradores ya tienen acceso a todas las sedes."). Las filas de
`GET /facilities/permissions/` traen `user_role` y `has_all_access`.

**Campos de `Facility`:** `name` (único por tenant entre las sedes vigentes), `type`
(`farm`/`room`/`pen`/`other`, default `farm`) y `address` son requeridos; `is_active`
y `version` (solo lectura). Un nombre duplicado devuelve `400`. El nombre de una sede eliminada (borrado
suave) queda libre: se puede crear otra sede, o renombrar una, con ese nombre.

**`UserFacilityPermission` (híbrido):** hoy solo controla **a qué sedes** accede un
usuario, y lo hace en todos los listados y agregados con sede: un usuario con filas
asignadas ve únicamente esas sedes, y un usuario al que nunca se le asignó una sigue
viendo el consolidado. Las notificaciones siguen la misma regla: la actividad y las alertas de
un registro de otra sede no le llegan (ver Notifications, Destinatarios). El recorte se suma
al de tenant, nunca lo sustituye.

**Retirar la última sede no abre el consolidado.** El primer acceso que recibe un usuario
lo marca como acotado (`User.facility_access_restricted`, que no se apaga al retirar
accesos). Si después se le quita su última sede, o esa sede se elimina,
`permitted_facility_ids(user)` devuelve un conjunto vacío, no `None`: sus listados y el
pull de `/sync/` salen vacíos y escribir con `facility` responde `400` ("No tienes acceso
a esta sede."), hasta que un administrador le asigne otra sede. Antes quedaba sin filas y,
por tanto, sin restricción (veía todo el tenant). El admin sigue sin restricción aunque
tenga la marca. La migración `facilities 0005_mark_restricted_users` marca a quienes ya
tenían algún acceso. No hay endpoint que apague la marca.

El campo `role`
existe en el schema pero **no se usa para autorización todavía**: el rol efectivo
sigue siendo `User.role` (global). No hay endpoint de update; para cambiar un acceso
se borra y se recrea. Asignar una sede de otro tenant o repetir una asignación
`(user, facility)` existente devuelve `400`.

Un usuario acotado que pide `?facility=` de una sede que no tiene asignada recibe una
lista vacía, no sus datos. El histórico de finanzas es la excepción, porque no se puede
servir recortado: `GET /finance/statements/` sin `?facility=` (el consolidado) se le rechaza
con `403`, igual que `statements/range/` y que el detalle `GET /finance/statements/{id}/` de
una fila consolidada, con el mismo `detail`; con `?facility=` de una de sus sedes recibe el
histórico de esa sede, y con el de otra, `403` (ver
[Histórico consolidado y por sede](#finance--apiv1finance)).

**Escritura con sede.** La restricción también vale al escribir, no solo al leer. Un
usuario con filas de `UserFacilityPermission` (cualquier rol, admin incluido: igual que en
las lecturas, lo activa tener alguna fila) solo puede mandar en `facility` una de sus sedes
permitidas. Aplica a `POST`, `PUT` y `PATCH` de `animals`, `crops`, `production/batches`,
`inventory/supplies`, `inventory/tools`, `finance/purchases` y `finance/losses`, a cada fila
de sus importes (`.../import/`) y al push de `/sync/`, que reutiliza los mismos serializers.
Un usuario al que nunca se le asignó una sede no cambia; uno acotado que se quedó sin
sedes no puede escribir en ninguna.

- Una sede del tenant fuera de las permitidas responde `400` con el error en el campo:
  `{"detail": "Hay errores en los campos enviados. ...", "errors": {"facility": ["No tienes
  acceso a esta sede."]}}`. Una sede de otro tenant o inexistente sigue siendo el `400` de
  siempre (`"Clave primaria ... inválida - objeto no existe."`).
- `POST /health/vaccines/` (y su importe): la vacuna no tiene sede propia, así que la regla
  cae sobre el animal. Un animal de una sede no permitida, o sin sede (es del consolidado,
  que el usuario acotado no ve), responde `400` con
  `"errors": {"animal": ["No tienes acceso a la sede de este animal."]}`.
- Crear sin `facility` o con `facility: null` **se admite**, también a un usuario acotado
  (igual que en `/sync/`): el registro queda en el consolidado, así que el usuario no lo
  vuelve a ver en sus listados. Para que aparezca en su sede, el cliente debe mandarla.
- Editar (`PUT`, `PATCH`) un registro que ya está en una sede no permitida, o sin sede,
  responde `404`, igual que su detalle: el queryset lo oculta y el serializer no llega a
  correr. Mover un registro propio a una sede no permitida es el `400` de arriba.
- Importes: `production/batches`, `inventory/supplies` e `inventory/tools` reportan la fila
  como error (`errors[].detail` trae el mensaje) y guardan las válidas, como con cualquier
  fila inválida. `animals`, `crops` y `health/vaccines` rechazan el archivo entero
  (`VALIDATION_FAILED`), con `errors[].fields.facility` (o `.animal`) en
  `["Campo 'facility': No tienes acceso a esta sede."]`.
- `POST /facilities/permissions/` no cambia de códigos: un `user` o `facility` de otro
  tenant, y también uno inexistente, responden `400` con `"No pertenece a tu tenant."`.
  Ahí el admin elige entre todas las sedes del tenant, no entre las suyas.
- `finance/purchases` y `finance/losses` siguen exactamente la misma regla: una sede del
  tenant fuera de las permitidas es el `400` de arriba (`errors.facility`), en `POST`, `PUT` y
  `PATCH`; sin `facility` o con `null` se admite; editar una compra o una pérdida de una sede
  que el usuario no ve es `404`. Una sede de otro tenant o inexistente cambió de texto en
  estos dos módulos: era `"No pertenece a tu tenant."` y ahora es el mismo
  `"Clave primaria ... inválida - objeto no existe."` que en los demás, que no confirma que
  esa sede exista en otro tenant. Sigue siendo un `400` sobre `errors.facility`.
- **Sede eliminada.** `facility` con una sede eliminada (borrado suave) se comporta como en las
  lecturas, donde `?facility=` la trata como inexistente. Crear un registro con ella, o mover
  uno a ella, responde `400` con `"errors": {"facility": ["Esa sede fue eliminada. Elige otra
  sede."]}`; en los importes es `"Campo 'facility': Esa sede fue eliminada. Elige otra sede."`
  (`animals`, `crops`) o el `detail` de la fila (`production/batches`, `inventory/*`), y en el
  push de `/sync/` un `rejected` con el mismo `errors.facility`. La excepción es un registro
  que **ya tenía** esa sede cuando se eliminó: borrar una sede no toca los registros que la
  usan, así que un `PUT` (o el outbox de `/sync/`) que reenvía el registro entero con la
  misma `facility` se acepta. Salir de la sede eliminada (a una viva o a `null`) siempre se
  puede; volver a ella, no. La regla de permiso corre primero: a quien no tiene la sede se
  le responde "No tienes acceso a esta sede.", sin decirle si está eliminada.

**Modelos con sede:** `Animal`, `Crop`, `ProductionBatch`, `Supply`, `Tool`, `Purchase` y
`LossRecord` tienen un FK `facility` (`on_delete=PROTECT`), escribible desde sus
serializers. Es nullable en la base por los registros anteriores, pero obligatorio al crear
(ver [Sede obligatoria](#sede-obligatoria)). En `Animal` convive con el campo de texto `location` (aún no
reemplazado). `VaccineRecord` **no** tiene sede propia: hereda la de su animal, que es la
única fuente de verdad. No se puede borrar una sede con registros asociados.

#### Sede obligatoria

Ningún módulo operativo crea registros sin sede: `facility` es obligatorio al **crear**
animales, cultivos, lotes de producción, insumos, herramientas, compras y pérdidas, por
REST, por importe CSV (`POST .../import/`) y por el push de `/sync/` (los
`*SyncWriteSerializer` heredan el campo). Un alta sin `facility`, o con `facility: null`, es un
`400` por campo (`errors.facility`, código `facility_required`, mensaje en el recuadro de
errores de arriba). La implementa `PermittedFacilityField` (`core/fields.py`), así que la
misma regla de sede permitida, tenant y sede borrada corre en el mismo punto.

Financial records reject referenced resources from another tenant or facility. Purchase
items, production sales, losses, expenses, and work logs apply this rule on create and
update, including sync writes. Suppliers belong to the tenant rather than a facility.
Production origins and stock references, animal mothers, and health supplies also require
access to the referenced facility. Historical unassigned references remain available to
unrestricted users where the relevant serializer permits them.

- **Datos existentes.** La regla es solo de escritura nueva; no hay migración ni se toca
  ningún registro. Uno anterior sin sede se sigue leyendo y editando (`PATCH`, `PUT` u outbox)
  sin mandar `facility`. Se le puede asignar una sede. Lo que se rechaza es quitarle la sede a
  un registro que ya la tiene (`facility: null` es `400`); uno que nunca la tuvo puede seguir
  sin ella.
- **Importes CSV.** Un archivo no suele traer sede, así que el cuerpo admite `facility` en la
  raíz (`{"facility": "<uuid>", "records": [...]}`) que se copia a las filas que no traen la
  suya; una fila con `facility` propio la conserva. Cada fila pasa por el mismo campo (tenant,
  permisos, sede borrada). Sin sede ni en la fila ni en la raíz, el importe se rechaza
  entero: animales y cultivos como `VALIDATION_FAILED` (la fila lleva `Campo 'Sede': ...`), insumos,
  herramientas y lotes con `created: 0` y el mensaje en `errors[].detail`.
- **Sin sede en el tenant.** Un tenant sin ninguna sede no puede crear nada: el mensaje manda a
  crear la primera (`POST /facilities/`, solo Admin). Semilla tiene exactamente una. El servidor no elige
  la sede por el cliente: la manda el cliente (terracore-front usa la sede activa o, si el tenant
  tiene una sola, esa).
- **Fuera de la regla.** Las vacunas no tienen sede propia (la heredan del animal, y un animal
  nuevo ya la trae), los proveedores son del tenant entero y las sedes no pertenecen a otra sede.

#### Filtro `?facility=<uuid>`

Aceptado por los listados y los agregados que leen esos modelos:

| Endpoint | Efecto del filtro |
|---|---|
| `GET /animals/` | Animales de esa sede |
| `GET /crops/` | Cultivos de esa sede |
| `GET /production/batches/` | Lotes de esa sede |
| `GET /inventory/supplies/`, `GET /inventory/tools/` | Stock y herramientas de esa sede |
| `GET /inventory/supplies/stats/` | Cantidades por categoría, solo de esa sede |
| `GET /inventory/movements/` | Movimientos de insumos de esa sede |
| `GET /health/vaccines/` | Vacunas de los animales de esa sede (`animal__facility`) |
| `GET /dashboard/` | Las 7 métricas acotadas (las vacunas, vía `animal__facility`) |
| `GET /finance/summary/` | P&L del mes de esa sede; el payload incluye `facility` |
| `GET /finance/statements/`, `GET /finance/statements/{id}/` | Histórico de P&L guardado de esa sede (sus filas, nunca las consolidadas) |
| `GET /finance/statements/range/` | P&L del rango de esa sede, al vuelo |
| `GET /finance/batch-costs/` | Ranking de márgenes de los lotes de esa sede |
| `GET /finance/purchases/` | Compras registradas contra esa sede |
| `GET /finance/losses/` | Pérdidas registradas contra esa sede |

Reglas:

- **Sin el parámetro la respuesta es consolidada** (todas las sedes), que es el
  comportamiento previo. Ningún cliente existente cambia de comportamiento.
- Una sede inexistente, con soft-delete, de otro tenant o un uuid mal formado devuelve
  `400 {"detail": "Sede no encontrada."}`, nunca una lista vacía que se leería como
  "esta sede no tiene datos".
- Los registros **sin sede asignada** (solo los anteriores a que la sede fuera obligatoria)
  solo aparecen en el consolidado. Mientras queden
  datos sin asignar, la suma de las sedes no da el consolidado.
- `GET /finance/statements/`, `GET /finance/statements/{id}/` y `statements/range/` aceptan
  el filtro desde que el histórico se guarda también por sede (`FinancialStatement.facility`):
  sin él responden el consolidado y con él, el de esa sede, que son filas distintas. A
  diferencia de los listados, un usuario acotado que pide una sede que no es suya recibe
  `403`, no una lista vacía (ver [Finance](#finance--apiv1finance)).
- `GET /finance/suppliers/` es siempre consolidado: un proveedor se contrata a nivel de
  empresa y se le compra desde cualquier sede, así que `Supplier` no tiene columna de
  sede. El parámetro se ignora en vez de devolver `400`, para que un cliente con selector
  de sede global pueda seguir cargando el catálogo. La sede vive en la compra
  (`/finance/purchases/?facility=`), que es donde el dato existe.

---


#### Ubicaciones de cada sede (`/api/v1/facilities/locations/`)

Catálogo de lugares dentro de una sede (Potrero 1, Gallinero 2, Bodega), compartido por
Animales, Cultivos, Insumos y Producción. Los registros guardan la ubicación como texto;
el catálogo es la lista que ofrecen los formularios. CRUD para Operario y Admin
(`?facility=<uuid>` filtra), acotado a las sedes permitidas. El nombre es único por sede
sin distinguir mayúsculas. Renombrar (`PATCH name`) renombra el mismo texto, sin
mayúsculas y en la misma sede, en animales y su historial de ubicaciones, cultivos,
insumos, lotes y eventos de salud (`facilities.services.rename_location`, con `.update()`:
no cuenta como traslado). Cambiar de sede (`PATCH facility`) mueve con ella los animales,
cultivos, insumos y lotes vivos de la sede de origen con esa ubicación
(`facilities.services.move_location`); cada animal se guarda con `.save()`, así que su
historial registra el traslado desde hoy, y el historial pasado y los eventos de salud
conservan su sede. La sede de destino debe estar activa (`400 errors.facility`) y no tener
ya ese nombre (`400 errors.name`). Borrar solo la quita del catálogo. Viaja por `/sync/`
(`locations`), que renombra y mueve igual que REST.

### Exports (`/api/v1/exports/`)

Solicitud y aprobación de exportaciones CSV. **Requiere plan Profesional o Enterprise**
en todos los endpoints (`IsProfessionalOrEnterprise`); los planes Trial y Semilla reciben `403`.
Además, ningún endpoint admite el rol Colaborador (`readonly`): `request/`, `check/` y
`consume/` requieren Admin u Operador (`IsAdminOrOperator`), igual que el front
(`useRole.ts`, que ya ocultaba el botón de exportar a Colaborador). Aprobar y rechazar
además requieren específicamente rol Admin (`IsAdminRole`, ya excluía a Colaborador y
Operador). Un Colaborador recibe `403` incluso para consultar o consumir una solicitud ya
aprobada de otro usuario del mismo tenant: el rol bloquea el endpoint entero, no solo la
creación.

**Where approval is enforced.** The CSV is built on the device from data the user can already
read (offline included), so the approval governs the export flow, not access to the rows.
The server enforces what it can: `consume/` is a conditional update, so one approval yields one
consume; every step (`EXPORT_REQUEST`, `EXPORT_APPROVE`, `EXPORT_REJECT`, `EXPORT_CONSUME`) and
every exported file reported through `POST /notifications/log-csv/` (`EXPORT`, with
`detail.approved` false when no approval of that user and module exists in the last 24 h) is
written to the audit trail (see "Audit trail").

| Method | Path | Auth | Plan | Rol | Description |
|--------|------|:----:|------|-----|-------------|
| `POST` | `/exports/request/` | Yes | Profesional/Enterprise | Admin/Operador | Crea una solicitud de exportación (`module`, `row_count`) en estado `pending`, o ya `approved` para un Admin de Profesional o Enterprise; responde `{id, approved}` |
| `GET` | `/exports/check/?module=<módulo>` | Yes | Profesional/Enterprise | Admin/Operador | Indica si hay una exportación aprobada pendiente de consumir para ese módulo; a un Admin de Profesional o Enterprise sin una se la crea ya aprobada |
| `POST` | `/exports/{id}/consume/` | Yes | Profesional/Enterprise | Admin/Operador | Marca una exportación aprobada como `consumed` |
| `PATCH` | `/exports/{id}/approve/` | Yes | Profesional/Enterprise | Admin | Aprueba una solicitud `pending` |
| `PATCH` | `/exports/{id}/reject/` | Yes | Profesional/Enterprise | Admin | Rechaza una solicitud `pending` |

Módulos válidos: `animales`, `cultivos`, `insumos`, `herramientas`, `produccion`,
`salud`.

**Profesional y Enterprise: el Admin exporta sin aprobación** (decisión de la dueña, 2026-11-17;
`exports/services.py`). Para un Admin de un tenant Profesional o Enterprise, `check/` sin una aprobación
vigente crea la fila ya `approved` (con `approved_at`, sin avisar a nadie) y `request/` la
crea así, de modo que el cliente descarga sin paso de solicitud y luego consume como siempre.
La fila queda como registro de quién exportó qué y cuándo. El Operador sigue el flujo de
solicitud y aprobación. Una prueba vencida no
recibe esa aprobación (no conserva el flujo de exportación).

#### Exportar en solo lectura

Una cuenta morosa (`past_due`) o cancelada (`cancelled`) está en solo lectura (ver Billing), pero
conserva el flujo de exportación para poder llevarse sus datos: `TrialExpiredMiddleware` deja
pasar estas cuatro escrituras, cada una con su método, y ninguna otra:
`POST /exports/request/`, `PATCH /exports/{id}/approve/`, `PATCH /exports/{id}/reject/` y
`POST /exports/{id}/consume/`. Las reglas de la tabla de arriba no cambian: plan Profesional o
Enterprise (Semilla no exporta en ningún estado), el rol de cada paso y una solicitud aprobada
por un administrador antes de consumir. El backend no genera el archivo: el cliente lo arma con
los datos que ya puede leer, y estos endpoints son el registro de quién pidió y quién aprobó.

| Estado de la cuenta | Flujo de exportación | Resto de escrituras |
|---|---|---|
| `active`, o `trial` con la prueba vigente | Sí | Sí |
| `active` con cancelación programada (los 30 días de aviso) | Sí | Sí |
| `past_due` (morosa), con o sin cancelación programada | Sí | `403` de solo lectura |
| `cancelled` (la cancelación ya se aplicó) | Sí | `403` de solo lectura |
| `trial` con la prueba vencida y sin tarjeta | `403` de solo lectura | `403` de solo lectura |
| Tenant inactivo (`active=false`) | `403 tenant_inactive`, también `check/` | `403 tenant_inactive` |

"Sí" es siempre con el plan y el rol de la tabla de endpoints. La prueba vencida sin tarjeta
queda fuera porque nunca hubo una suscripción (y una prueba corre en Semilla, que no exporta); el
tenant inactivo, porque no es solo lectura: no puede leer nada (ver "Tenant inactivo").
`POST /notifications/log-csv/`, con el que el cliente anota la exportación en la actividad, no
está en la excepción: en solo lectura responde `403` y esa exportación no queda en el historial
de actividad (sí en las solicitudes de exportación). La descarga completa de los datos al cerrar
la cuenta es otra función, que no existe todavía.

---

### Billing — `/api/v1/billing/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/billing/status/` | Yes | Plan, tipo de operación, `limits` (topes y uso de usuarios y sedes), `tools_enabled`, `sellable_plans`, trial, estado de facturación, cancelación programada y tarjeta (`has_payment_method`, `payment_method_needs_update`; `last_four`, `card_brand` y `recent_payments` solo para Admin, ver "Tarjeta en `status/`"), `referral_code` y `referral_editable` |
| `PATCH` | `/billing/status/` | Admin | Cambiar el tipo de operación del tenant |
| `POST` | `/billing/activate/` | Admin | Activa un código de licencia (ver abajo) |
| `POST` | `/billing/referral/` | Admin | Fija el código de referido del tenant, una sola vez (ver abajo) |
| `GET` | `/billing/payment-method/` | Admin | Tarjeta registrada (marca y últimos 4 dígitos) |
| `POST` | `/billing/payment-method/` | Admin | Registrar o reemplazar tarjeta: crea la fuente de pago en Wompi y solo guarda si queda `AVAILABLE` (ver "Registrar la tarjeta") |
| `DELETE` | `/billing/payment-method/` | Admin | Quitar tarjeta y anular su fuente de pago en Wompi. Un tenant `active` pasa a `past_due`, salvo que tenga cancelación programada o una licencia activa (ver abajo) |
| `GET` | `/billing/payments/` | Admin | Histórico de pagos (paginado) |
| `POST` | `/billing/cancel/` | Admin | Programar cancelación con 30 días de aviso |
| `DELETE` | `/billing/cancel/` | Admin | Revocar una cancelación aún no efectiva (`400` si ya surtió efecto) |
| `POST` | `/billing/webhook/` | No | Webhook de Wompi (firmado, no requiere JWT; ver "Webhook de Wompi") |

#### Límites del plan y Herramientas

`GET /billing/status/` incluye `tools_enabled` (`true` en Profesional y Enterprise: el módulo
Herramientas, `/inventory/tools/`, exige `IsProfessionalOrEnterprise`) y `limits`:

```json
"limits": {
  "users":      {"limit": 5, "used": 3, "remaining": 2, "reached": false, "next_plan": "profesional"},
  "facilities": {"limit": 1, "used": 1, "remaining": 0, "reached": true,  "next_plan": "profesional"}
}
```
`limit`/`remaining` son `null` en Enterprise (sin tope) y `next_plan` es `null` cuando no hay un
plan superior. Semilla: 5 usuarios y 1 sede; Profesional: 10 usuarios y 5 sedes.

#### Código de referido

El código identifica al vendedor que trajo al cliente, para pagarle la comisión
cuando el cliente paga. No se vuelve a pedir al pagar: vive en
`Tenant.referral_code` y cada `Payment` guarda una copia (`Payment.referral_code`)
al crearse, así la comisión queda trazable aunque el tenant cambie después.

Se fija en tres momentos, con las mismas reglas (`billing.services.apply_referral_code`):
`POST /auth/register/`, `POST /auth/google/` con `referral_code` opcional (solo se
aplica si la cuenta es nueva; en una existente se ignora sin error; uno inválido
es `400` y no crea la cuenta) y `POST /billing/referral/`.

`POST /billing/referral/` con `{"referral_code": "DANI10"}` (solo Admin, tenant del
JWT, throttle `billing_referral` 20/hora). Responde `200`
`{"detail": "Código de referido guardado.", "referral_code": "DANI10"}`.
Es set-once: si el tenant ya tiene uno distinto, `400` `{"detail": "Tu cuenta ya
tiene un código de referido."}`; el mismo código es idempotente (`200`). Código
vacío o inexistente/inactivo: `400` con `errors.referral_code`. Con un pago
aprobado ya no se puede fijar (`400`). Rol distinto de Admin: `403`.

`GET /billing/status/` expone `referral_code` (`string|null`) y `referral_editable`
(`true` si no tiene código y aún no tiene pagos aprobados). Nunca expone el nombre
del vendedor.

#### Activar una licencia

**Planes a la venta (`SELLABLE_PLANS`).** Solo se activa un plan de esa lista (variable de
entorno, separada por comas). Producción la deja en `semilla` por defecto; local y staging abren
los tres. Una licencia de un plan fuera de la lista responde `400` con `code:
"plan_not_available"` en `billing/activate/` y en `errors.license_code` del registro, y no se gasta.
El admin de Django tampoco deja cambiar un tenant a ese plan; uno que ya lo tiene lo conserva.
`GET /billing/status/` devuelve `sellable_plans` y el cliente oculta las ofertas de los demás.

`POST /billing/activate/` con `{"license_code": "..."}` deja la cuenta igual
que un registro con licencia: `plan` de la licencia, `active=true`,
`billing_status="active"`, `trial_ends_at=null`, `next_billing_date=null` (la
licencia no se cobra con la tarjeta) y sin cancelación programada
(`cancellation_requested_at`/`cancellation_effective_at` en `null`). Así un
tenant cancelado o moroso sale de solo lectura en el acto y la tarea de
cancelaciones no lo vuelve a cancelar. Código vacío, que no es texto, inválido
o usado: `400`; rol distinto de Admin: `403`. El canje bloquea la fila del
código, así que de dos canjes simultáneos del mismo código solo uno lo activa y
el otro recibe `400 {"detail": "Código inválido o ya utilizado."}`.

Una licencia activa cubre el servicio: el tenant canjeó un código, su cuenta no
está cancelada y no tiene ciclo de cobro propio (`next_billing_date=null`).
Mientras lo esté, la tarjeta no es de lo que depende:

- `DELETE /billing/payment-method/` borra la tarjeta (`204`) sin cambiar
  `billing_status`. Antes lo dejaba en `past_due` (solo lectura) aunque la
  licencia lo cubría. Sin licencia activa, un tenant `active` sin cancelación
  programada sigue pasando a `past_due`; en prueba, moroso o cancelado no
  cambia.
- El resultado tardío por webhook de un cobro que quedó `pending` antes de
  activar la licencia actualiza el pago, pero no el tenant (ver "Cobros
  pendientes y pagos tardíos").

#### Tipo de operación

`GET /billing/status/` incluye `operation_type`, que dice qué produce el cliente
y por tanto qué módulos le corresponden: `ganadera` esconde Cultivos, `agricola`
esconde Animales y `mixta` muestra ambos. El default es `mixta`, así que ningún
tenant existente pierde de vista un módulo que ya usaba.

```json
{ "operation_type": "mixta" }
```

`PATCH /billing/status/` lo cambia y solo lo puede llamar un admin. Acepta un
único campo y devuelve el valor guardado:

```json
{ "operation_type": "agricola" }
```

Un valor fuera de `ganadera|agricola|mixta` es `400`. Vive en `/billing/status/`
y no en una ruta propia porque es el endpoint que el cliente ya consulta antes de
pintar el menú: separarlo obligaría a dos llamadas para la misma decisión.

El backend no bloquea los módulos por tipo de operación: `operation_type` decide
qué se muestra, y el gate de acceso sigue siendo el plan y el rol.

#### Tarjeta en `status/`

`GET /billing/status/` incluye `last_four` y `card_brand` de la tarjeta
registrada (`null` para ambos si no hay ninguna): la pantalla de Suscripción
pinta la tarjeta con esta misma respuesta, sin pedir
`GET /billing/payment-method/` aparte.

**Solo para el Admin.** La tarjeta y los pagos son del administrador del tenant:
`GET /billing/payment-method/` y `GET /billing/payments/` responden `403` a
cualquier otro rol (**cambio de contrato:** antes los leía cualquier usuario del
tenant). `GET /billing/status/` lo sigue leyendo todo rol, porque de ahí salen
el plan, los topes y los módulos, pero a quien no es Admin le llega con
`last_four: null`, `card_brand: null` y `recent_payments: []` (las claves siguen
presentes) y con el resto de campos igual, incluidos `has_payment_method` y
`payment_method_needs_update`, que dicen si hay una tarjeta cobrable y no cuál.

`has_payment_method` es `true` solo si la tarjeta **se puede cobrar**, es decir,
si tiene fuente de pago de Wompi. **Cambio de contrato:** antes era `true` con
cualquier tarjeta guardada. Una tarjeta guardada antes de las fuentes de pago
solo tiene el token de tarjeta, que Wompi no deja volver a usar: para el cobro
cuenta como no tener tarjeta, y así la muestra este endpoint:

| Caso | `has_payment_method` | `payment_method_needs_update` | `last_four`, `card_brand` |
|---|---|---|---|
| Sin tarjeta | `false` | `false` | `null` |
| Tarjeta con fuente de pago | `true` | `false` | los de la tarjeta |
| Tarjeta anterior, sin fuente de pago | `false` | `true` | los de la tarjeta |

Con `payment_method_needs_update=true` el cliente le pide al administrador que
ingrese la tarjeta de nuevo (`POST /billing/payment-method/`, que la reemplaza).
Hasta entonces el cobro la trata como "sin tarjeta": el cobro mensual deja al
tenant `past_due` y una prueba vencida sigue en solo lectura.

#### Registrar la tarjeta

El navegador tokeniza la tarjeta contra Wompi con la llave pública y pide los
tokens de aceptación (`GET {WOMPI_BASE_URL}/merchants/info` con el header
`x-merchant-public-key`). El pagador debe aceptar en pantalla los dos documentos
de Wompi (términos y condiciones, y autorización para el tratamiento de datos
personales) antes de enviar. `POST /billing/payment-method/`:

```json
{
  "wompi_token": "tok_test_...",
  "last_four": "4242",
  "card_brand": "VISA",
  "acceptance_token": "<presigned_acceptance.acceptance_token>",
  "accept_personal_auth": "<presigned_personal_data_auth.acceptance_token>"
}
```

Los cinco campos son obligatorios (`400` con `errors` por campo si falta alguno;
`last_four` son 4 dígitos). El backend crea la **fuente de pago** en Wompi
(`POST /payment_sources`, con la llave privada y el correo del admin más antiguo
del tenant) y responde `201 {"last_four", "card_brand", "created_at"}` solo si
Wompi la deja en `AVAILABLE`. Nunca devuelve el token ni el id de la fuente de
pago. Con ella se cobra cada mes: el token de tarjeta no se vuelve a enviar.

Si no queda `AVAILABLE`, o Wompi responde con error, **no se guarda nada** (la
tarjeta anterior, si había, sigue siendo la del tenant) y la respuesta lleva
`detail` y un `code`:

| HTTP | `code` | Cuándo |
|---|---|---|
| `400` | `payment_source_pending` | La fuente de pago quedó `PENDING`: el banco pide 3-D Secure, que aún no está implementado para fuentes de pago |
| `400` | `payment_source_declined` | La fuente de pago quedó `DECLINED` |
| `400` | `payment_source_error` | Quedó en `ERROR`, `VOIDED` o en un estado desconocido |
| `400` | `payment_source_rejected` | Wompi respondió 4xx (token de tarjeta usado o vencido, token de aceptación vencido) |
| `502` | `payment_gateway_error` | Wompi no respondió o respondió 5xx |
| `503` | `payment_gateway_unavailable` | Falta `WOMPI_PRIVATE_KEY` o Wompi la rechaza (`401`): no es un problema de la tarjeta |

El `POST` tiene un cupo de 10 por hora y usuario (`429` al excederlo): cada alta
crea una fuente de pago con la llave privada del comercio.

Al reemplazar o quitar una tarjeta, su fuente de pago anterior se anula en Wompi
(`PUT /payment_sources/{id}/void`). Si esa llamada falla, el reemplazo o el
borrado siguen adelante y el fallo queda en el log con el id de la fuente.

#### Fin de la prueba

La prueba dura 14 días desde el alta (`POST /auth/register/` sin
`license_code`, o una cuenta nueva por `POST /auth/google/`), con o sin
tarjeta: el alta fija `trial_ends_at`, que `GET /billing/status/` devuelve con
`is_trial=true` y `days_remaining` desde el primer día. Registrar la tarjeta
después no la reinicia ni la alarga. Un registro con licencia no tiene prueba
(`trial_ends_at=null`). Antes `trial_ends_at` quedaba en `null` hasta la
primera tarjeta, así que sin tarjeta la prueba no vencía nunca.

Toda cuenta con `billing_status="trial"` tiene `trial_ends_at`, así que
`/billing/status/` lo envía siempre en prueba: `Tenant.save` abre los 14 días a
cualquier alta que no pase por el registro (admin, scripts) y la restricción
`tenant_trial_has_end_date` rechaza en la base una prueba sin fecha. La
migración `core.0014` dio 14 días desde el despliegue a las que no la tenían.

Cuando vence (`trial_expired=true`):

- **Con tarjeta**, la tarea diaria de fin de prueba la cobra (ver "Cobros
  pendientes y pagos tardíos").
- **Sin tarjeta**, la cuenta no cambia: sigue `active=true` y
  `billing_status="trial"`, en solo lectura. Las lecturas responden normal y
  las escrituras fuera de las rutas exentas responden
  `403 {"detail": "Tu acceso es de solo lectura. ...", "billing_status": "trial"}`.
  `POST /billing/payment-method/` y `POST /billing/activate/` siguen abiertas:
  con una tarjeta, la corrida diaria siguiente la cobra como cualquier fin de
  prueba; con una licencia, sale de la prueba en el acto. **Cambio de
  contrato:** antes pasaba a `active=false` y `billing_status="cancelled"`, y
  respondía `403 tenant_inactive` en todo endpoint, lecturas incluidas.

Los avisos de prueba (a 10 y 5 días del fin, y el de prueba vencida) los crea
cada día a las 04:00 (hora de Bogotá) la tarea
`billing.tasks.check_trial_notifications`, solo para usuarios de tenants que
siguen en `trial`.

#### Cancelación de suscripción

`POST /billing/cancel/` no corta el servicio en el momento. Fija
`cancellation_effective_at` a 30 días vista, que es el aviso que prometen los
Términos, y hasta esa fecha:

- el servicio sigue **activo y con escritura**,
- **no se cobra** ninguna renovación (el dispatcher mensual salta a los tenants
  con cancelación programada),
- se puede revocar con `DELETE /billing/cancel/`.

Si la prueba termina con la cancelación ya programada, tampoco se cobra el fin
de prueba: el tenant sigue en `trial` con la prueba vencida (solo lectura) hasta
la fecha efectiva, y ahí la cancelación se aplica como cualquier otra. Si la
revoca antes, la tarea diaria de fin de prueba lo cobra normalmente.

Cuando la fecha llega y la cancelación se aplica (`billing_status="cancelled"`),
ya no hay nada que revocar: `DELETE /billing/cancel/` responde `400` con un
`detail` que remite a activar una licencia, y no cambia nada. Antes respondía
`200` pero dejaba la cuenta cancelada y en solo lectura.

Es idempotente: repetir el `POST` devuelve la misma fecha, no la desplaza.

```json
{
  "detail": "Cancelación programada. Conservas el servicio hasta la fecha indicada.",
  "cancellation_requested_at": "2026-07-24T19:40:00Z",
  "cancellation_effective_at": "2026-08-23",
  "notice_days": 30
}
```

Llegada la fecha, la tarea diaria `billing.tasks.apply_scheduled_cancellations`
pone `billing_status = "cancelled"`. **No se borra ningún dato**: el tenant queda
en solo lectura (`active` sigue en `True`), de modo que el cliente puede seguir
consultando su información: las lecturas responden normal.

También puede exportarla si su plan incluye exportación: las cuatro escrituras
del flujo de exportación son la única excepción al solo lectura de una cuenta
`cancelled` o `past_due` (ver Exports, "Exportar en solo lectura"). El plan
Semilla no incluye exportación en ningún estado. **Cambio de contrato:** antes
`TrialExpiredMiddleware` las bloqueaba con `403` como cualquier otra escritura.

#### Webhook de Wompi

`POST /billing/webhook/` recibe el evento con la forma que documenta Wompi: el
`timestamp` va en la **raíz** y `signature` solo trae `properties` y `checksum`.

```json
{
  "event": "transaction.updated",
  "data": {"transaction": {"id": "1234-1610641025-49201", "reference": "TC-...", "status": "APPROVED", "amount_in_cents": 250000000}},
  "environment": "prod",
  "signature": {
    "properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
    "checksum": "<sha256 hex>"
  },
  "timestamp": 1530291411,
  "sent_at": "2018-07-20T16:45:05.000Z"
}
```

El checksum es SHA256 de los valores de `properties` (rutas relativas a `data`,
leídas del propio evento, en su orden), más el `timestamp`, más
`WOMPI_EVENTS_SECRET`, sin separadores; se compara sin distinguir mayúsculas y,
si viene el header `X-Event-Checksum`, debe coincidir. Antes el `timestamp` se
leía solo de `signature.timestamp`, que la documentación no trae, y un evento
real se rechazaba; esa posición se acepta aún como respaldo cuando la raíz no lo
trae. Sin `WOMPI_EVENTS_SECRET` se rechaza todo.

Every signed `transaction.updated` is stored once in `wompi_events` (unique by
transaction id, status and `timestamp`; only the checked fields, never the raw
payload) with its outcome: `applied`, `duplicate` events are answered 200 and not
applied again, `mismatch` when the amount or currency differs from the charge or the
`environment` is not the one of the keys in use (`test` for the sandbox, `prod`
otherwise), and `unknown_payment`. A mismatch never moves the charge. The periodic
poll applies the same amount and currency check. Admin: "Wompi events", read only.

- Firma inválida o evento fuera de la ventana anti-replay: `400`.
- Evento válido: `200`, también si no es `transaction.updated` o no se encuentra
  el pago (Wompi reintenta todo lo que no sea `200`).

**Ventana anti-replay y reintentos de Wompi.** Un evento solo se acepta si su
`timestamp` está a menos de 300 segundos de la hora del servidor. Ese
`timestamp` es el del evento, no el del envío, y Wompi reintenta un evento sin
respuesta `200` a los 30 minutos, a las 3 horas y a las 24 horas: los tres
reintentos caen fuera de la ventana y se rechazan. Un evento que no entró en su
primer envío no entra nunca por el webhook; lo recoge la consulta periódica.

**Consulta periódica.** `billing.tasks.poll_pending_payments` corre cada 10
minutos: pregunta a Wompi (`GET /transactions/{id}`, llave privada) por cada pago
`pending` que tiene id de transacción y aplica el estado igual que el webhook.
Aplicar dos veces el mismo estado final no cambia nada, así que webhook y
consulta pueden coincidir en cualquier orden. Un pago `pending` sin id de
transacción (el cobro no obtuvo respuesta de Wompi) no se puede consultar.

#### Cobros pendientes y pagos tardíos

Wompi crea toda transacción en `PENDING`, así que un cobro queda `pending` hasta
que llega su resultado, por `POST /billing/webhook/` (`transaction.updated`) o
por la consulta periódica:

- `APPROVED`: `billing_status="active"`, `trial_ends_at=null` y
  `next_billing_date` a 30 días.
- `DECLINED`, `VOIDED` y `ERROR`: el pago queda `declined` y el tenant
  `past_due`. `ERROR` antes se ignoraba. Un rechazo no degrada al tenant si ya
  tiene un cobro más reciente o si su cuenta está cancelada.
- `PENDING` no cambia nada.
- Repetir el estado que el pago ya tiene tampoco cambia nada: ni el pago ni el
  tenant. Antes un segundo `APPROVED` volvía a contar los 30 días desde ese día.

El cobro se hace con la fuente de pago de la tarjeta (`payment_source_id`), con
la firma de integridad (`signature`: SHA256 de referencia, monto en centavos,
moneda y `WOMPI_INTEGRITY_SECRET`) y `recurrent: true`. Si el fallo es de la
integración y no del cliente (falta `WOMPI_PRIVATE_KEY` o
`WOMPI_INTEGRITY_SECRET`, Wompi responde `401`, o responde
`422 INPUT_VALIDATION_ERROR` al cobro), no se registra pago ni se toca al tenant:
queda un log `CRITICAL` con el marcador `BILLING_WOMPI_MISCONFIGURED` y la
corrida del día siguiente lo reintenta. Cualquier otro error de Wompi (5xx, sin
respuesta, otros 4xx) sigue dejando el pago en `error` y al tenant `past_due`.

Con una licencia activa (ver "Activar una licencia") el pago se actualiza
igual, pero el tenant no cambia: un rechazo no lo deja `past_due` y un
`APPROVED` no le pone `next_billing_date`, así que el dispatcher mensual no
empieza a cobrarle. Antes pasaban las dos cosas con el resultado tardío de un
cobro que quedó `pending` antes de activar la licencia. Ese `APPROVED` es un
cobro por un período que la licencia ya cubre: deja el mismo log de doble
cobro (abajo) con `covered_by=license`.

Mientras un cobro esté `pending`, las tareas diarias (fin de prueba y
renovación mensual) no abren otro para ese tenant. Si pasan 3 días sin
resultado, el pago pasa a `error` y el tenant a `past_due`, igual que un cobro
que no llegó a Wompi. Si después llega `APPROVED`, se aplica igual.

Un moroso se reintenta cada día mientras no tenga cancelación programada: el
dispatcher mensual cobra a todo tenant `active` o `past_due` con
`next_billing_date` vencida. Un cobro de fin de prueba fallido (rechazado al
cobrar, rechazado después por el webhook o `pending` vencido) deja
`next_billing_date` en el día siguiente, así que `GET /billing/status/` ya no
lo muestra en `null` y el primer reintento es la corrida de mañana. Antes
quedaba `past_due` sin fecha, ningún proceso lo reintentaba y seguía en solo
lectura hasta activar una licencia.

Si Wompi aprueba tarde un cobro dado por fallido cuando otro pago aprobado ya
cubre días del mismo período (sus rangos de `period_start` a `period_end` se
solapan), el cliente pagó dos veces. El aprobado tardío se aplica igual y no se
reembolsa ni anula nada: el backend deja un log de nivel `error` con el
marcador `BILLING_DOUBLE_PAYMENT` (tenant, los dos pagos, sus referencias,
montos y períodos) para resolverlo a mano.

Un pago aprobado con una cancelación, programada o ya aplicada, que vence antes
del final del período pagado no se pierde: el tenant vuelve a `active` y
`cancellation_effective_at` pasa al final de ese período (el nuevo
`next_billing_date`). La tarea de cancelaciones no lo vuelve a cancelar antes
de esa fecha, el dispatcher no lo renueva, y el cliente puede revocar la
cancelación con `DELETE /billing/cancel/` si quiere seguir.

---

### Utility

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/health/` | No | Liveness probe con `SELECT 1`: `200 {"status": "ok"}` o `503 {"status": "db_error"}` |
| `POST` | `/waitlist/` | No | Add email to waitlist (Brevo) |

---

## Códigos HTTP

| Código | Cuándo ocurre | `detail` típico |
|--------|--------------|-----------------|
| `400` | Validación de campo, regla de negocio inválida, dato faltante | String en español con descripción del error |
| `401` | Sin token o token expirado | `"Tu sesión expiró. Inicia sesión de nuevo."` |
| `403` | Sin permiso por rol o plan | `"No tienes permiso para realizar esta acción."` |
| `404` | Recurso no existe o no pertenece al tenant | `"El recurso solicitado no existe."` |
| `429` | Rate limit excedido (reenvío de emails, etc.) | `"Demasiados intentos. Espera un momento..."` |
| `500` | Error interno inesperado | `"Ocurrió un error interno. Por favor intenta de nuevo más tarde."` |
| `502` | Servicio externo caído (Brevo, Google) | `"Error al contactar el servicio externo."` |
| `503` | Base de datos no disponible | `{"status": "db_error"}` (solo en `/health/`) |

> **Nota:** El código `409 Conflict` no se usa actualmente. Los duplicados de código (animal, insumo, herramienta) devuelven `400` con un mensaje descriptivo.

---

## Rate limiting

Public endpoints use per-IP limits. Authenticated import, export, sync, bulk
delete, report, payment method and profile upload operations use per-user limits.

| Endpoint | Límite | Dónde se aplica |
|---|---|---|
| `POST /auth/login/` | 10/min | DRF + nginx (5/min) |
| `POST /auth/refresh/` | 10/min | nginx |
| `POST /auth/register/` | 10/hora | DRF |
| `POST /auth/forgot-password/`, `/auth/reset-password/` | 5/hora | DRF |
| `POST /auth/confirm-email/`, `/auth/resend-confirmation/` | 20/hora | DRF |
| `POST /auth/google/` | 20/hora | DRF |
| `POST /billing/referral/` | 20/hora | DRF |
| `POST /billing/payment-method/` | 10/hora por usuario | DRF |
| `POST`, `DELETE /auth/users/me/avatar/` | 20/hora por usuario | DRF |
| `POST /auth/verification/` | 10/hora por usuario | DRF |
| Import actions | 20/hour per user | DRF, shared scope |
| Export workflow, CSV activity and health import template | 60/hour per user | DRF, shared scope |
| Sync pull and push | 120/min per user | DRF, shared scope |
| Bulk delete | 30/hour per user | DRF, shared scope |
| Finance reports and statements, dashboard, inventory statistics and animal health history | 120/min per user | DRF, shared scope |
| `POST /waitlist/` | 20/min | nginx (es vista Django, fuera de DRF) |

Al excederlos la respuesta es `429` con el cuerpo
`{"detail": "Demasiados intentos. Espera un momento e intenta de nuevo."}`,
el mismo lo corte DRF (que añade la cabecera `Retry-After`, en segundos) o
nginx (`application/json`; antes nginx contestaba un `503` sin JSON que el
cliente mostraba como error del servidor, y DRF contestaba "Solicitud fue
regulada (throttled)..."). Detrás de nginx la IP se toma de la
última entrada de `X-Forwarded-For` (`NUM_PROXIES = 1`), que es la que añade
el proxy y el cliente no puede falsificar. nginx recibe el tráfico a través de
Cloudflare: restaura la IP real desde `CF-Connecting-IP` solo cuando la conexión
viene de un rango publicado de Cloudflare (`set_real_ip_from`), así que el cupo
de nginx y el de DRF son por visitante y no del nodo de Cloudflare.

Los contadores de DRF se guardan en Redis (`CACHES`, la caché compartida) y son
uno solo para todos los workers de gunicorn: el límite de la tabla es el real,
no se multiplica por el número de workers ni se reinicia en cada deploy. Lo
mismo vale para el tope de 3 reenvíos por correo y hora de
`/auth/resend-confirmation/`. Si Redis no responde, los endpoints de la tabla
que limita DRF contestan `500` con el `detail` genérico y no se atienden (falla
cerrado, en vez de dejar pasar sin contar); el resto de la API no depende de
Redis. Ver `docs/DEPLOYMENT.md § Shared cache (throttle counters)`.

## Audit trail

`core.AuditEvent` (table `audit_events`) is the append-only record of sensitive actions:
tenant, user, the email typed on a failed login, action, model, object id, client IP
(`core.audit.client_ip`, the last `X-Forwarded-For` entry behind one proxy, the same rule as
`NUM_PROXIES`), JSON `detail` and time. `core.audit.log_action` writes it and the
`terracore.audit` log line. Recorded: `LOGIN`, `LOGIN_FAILED`, `LOGIN_GOOGLE`, `LOGOUT`,
`PASSWORD_CHANGE`, `PASSWORD_RESET`, `PASSWORD_RESET_LINK`; user `CREATE`/`UPDATE` (role,
status, email and position before and after)/`DELETE`; `CREATE`/`UPDATE`/`DELETE` of finance
records and the existing operational ones; the export steps above. No endpoint lists, edits or
deletes it: `save()` on an existing row, `delete()`, `QuerySet.update()` and `QuerySet.delete()`
raise, and `/lw-console/` shows it read-only. Deleting a notification does not touch it.

## Internal commercial API

`/internal/commercial/v1/` serves Lúmina OS, and only Lúmina OS, the commercial facts of
TerraCore under contract v1 of LW-STD-IPI (the contract is vendored in luminaw-os-back,
`contract/internal-commercial/v1`). It is off unless `INTERNAL_COMMERCIAL_API_ENABLED`, has no
public schema and answers every error as an RFC 9457 problem.

- **Authentication**: a network check (`INTERNAL_COMMERCIAL_EDGE`: `private-network` needs
  `X-TerraCore-Internal-Hop: 1`, set only by the proxy's private server; `cloudflare-access`
  verifies `Cf-Access-Jwt-Assertion` against `CF_ACCESS_AUD`, skipped when it is empty) plus a
  single-use EdDSA JWT signed by Lúmina OS with a key of `INTERNAL_COMMERCIAL_PUBLIC_KEYS`,
  audience `INTERNAL_COMMERCIAL_AUDIENCE` and a scope per resource. Every request is logged in
  `commercial_internal_access_log`, never the token.
- **Accounts**: each tenant is an `organization` account. Only ids, dates, status, plan, member
  count and subscription status leave: never the name, NIT, people or farm data.
- **Plans, subscriptions, payments**: the three plans with their Wompi list price in COP every
  30 days (`custom_pricing` for Enterprise, DR-14); one subscription per tenant
  (`sub_<tenant id>`) from its `billing_status`, priced at what the tenant is charged
  (`billing.wompi_service.tenant_amount_cents`: the agreed `Tenant.custom_price_cents` on
  Enterprise, set in the admin, else the list price); `Payment` rows with their status
  mapped (`approved` to `succeeded`, `declined` and `error` to `failed`). A new agreed
  price emits `subscription.plan_changed` with the previous price.
- **Erasure (V-09)**: `Payment.tenant` is `PROTECT`, so a tenant that ever paid is not
  deleted but erased (`commercial.services.erasure.erase_tenant`, admin action "Borrar los
  datos del cliente"): users, farm data and the stored card are deleted, the row keeps
  only the opaque id its payments point to (`erased_at`, name "Cuenta eliminada"), the
  subscription ends as `canceled` and `account.erased` is emitted. Audit events and
  license rows are kept. A tenant without payments is simply deleted.
- **MRR**: the console and the admin compute it per `commercial-model.md`
  (`commercial.metrics`): only provider-charged subscriptions in `active` or `past_due`,
  at their own price normalized to a month (price / (30 x 12/365)); trials, licenses and
  cancelled tenants count zero.
- **Events**: an outbox (`commercial_events`, gap-free `sequence`) written by `Tenant` and
  `Payment` signals in the same transaction as the change; kept 180 days.
- **Profile**: `/profile` builds the commercial profile from the catalog's product and
  technical records (§ Product catalog), the ones Lúmina OS edits.
- **Activity**: `commercial.tasks.snapshot_daily_activity` (beat, 00:30 Bogotá) counts people
  with an audit action (sign-in or audited write) per day; no user id is stored.

Local: `docker compose -f docker-compose.yml -f docker-compose.os.yml up -d` with the OS stack
up joins `os-net` as `terracore-api`; `python manage.py seed_commercial_demo` fills fictitious
tenants (DEBUG only).

## Product catalog

The `catalog` app keeps the facts TerraCore's landing, guide and app share: product
identity and value proposition, features, plans with their prices and limits, FAQs and
the product's technical map. Contract: `contract/catalog/v1/openapi.yaml` (with
`SHA256SUMS`), adopted from mikairo-back so Lúmina OS reads every product the same way;
only `PublicParameters` is TerraCore's.

- **Public read** (`/api/v1/public/`, no authentication, `GET` only): `product`,
  `features[/{code}]`, `plans[/{code}]`, `faqs[/{code}]` and `parameters`. Without
  `?lang` every text is `{"es", "en"}`; `?lang=es|en` resolves it. `plans` takes
  `?currency=COP|USD`, `features` takes `status`, `category` and `highlighted`, `faqs`
  takes `surface` and `category`. Answers carry `ETag` and `Cache-Control` (`304` on
  `If-None-Match`), are throttled per IP (`public_catalog`) and fail as RFC 9457
  problems. Only active plans, published FAQs and features that are not deprecated
  are shown. `parameters` publishes what the app enforces in code: legal document
  versions, currency, trial days, billing period and cancellation notice.
- **Internal management** (`/internal/catalog/v1/`, off unless
  `INTERNAL_CATALOG_API_ENABLED`): `product` and `technical` (`GET`, `PATCH`),
  `features`, `plans` and `faqs` (`GET`, `POST` with an optional `Idempotency-Key`,
  `PATCH` and `DELETE` by code). Same service JWT and network check as the commercial
  API, scopes `catalog:read` and `catalog:write`; `PATCH` honours
  `If-Unmodified-Since` (`409 stale_update`). Every request lands in the internal access
  log and every change in `CatalogChangeLog`. A feature still linked to a plan cannot be
  deleted.
- **Rebuilds**: after a change, one debounced task calls each HTTPS hook in
  `CATALOG_REBUILD_WEBHOOK_URLS` so the static sites rebuild with the new copy.
- **First load**: `python manage.py seed_catalog` (`--sync` rewrites the seeded
  records). The copy is the landing's; paid prices come from
  `billing.wompi_service.PLAN_AMOUNTS_CENTS` and limits from `core/plan_limits.py`, so
  the catalog never advertises what the app does not charge or enforce. Enterprise is
  `custom` with no price. The technical map starts empty: Lúmina OS fills it, or
  `python manage.py import_technical_profile <file>` loads a JSON file kept on the
  server.
- The catalog is the advertised copy, not what billing charges: changing a price here
  does not change `PLAN_AMOUNTS_CENTS`.
