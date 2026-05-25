# TerraCore API Reference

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
| Access | 15 minutes | Include in every request |
| Refresh | 7 days | Rotate on use — old token invalidated |

## Response Format

**Success (2xx):**
```json
{
  "data": {...},
  "message": "Operation successful"
}
```

**Error (4xx / 5xx):**
```json
{
  "error": "ERROR_CODE",
  "detail": "Human-readable message"
}
```

## OpenAPI / Swagger

Full interactive documentation available at:

| URL | Description |
|-----|-------------|
| `/api/v1/schema/` | OpenAPI 3 schema (JSON/YAML) |
| `/api/v1/docs/` | Swagger UI |
| `/api/v1/redoc/` | ReDoc |

---

## Endpoints

### Auth — `/api/v1/auth/`

#### POST `/register/`
Register a new account. Sends confirmation email.

**Body:**
```json
{
  "email": "user@example.com",
  "password": "StrongPass123!",
  "first_name": "Juan",
  "last_name": "García"
}
```

#### POST `/login/`
Authenticate and receive tokens.

**Body:**
```json
{ "email": "user@example.com", "password": "StrongPass123!" }
```

**Response:**
```json
{
  "data": {
    "access": "<jwt>",
    "refresh": "<jwt>",
    "user": { "id": "...", "email": "...", "role": "admin" }
  }
}
```

#### POST `/refresh/`
Rotate the refresh token.

**Body:** `{ "refresh": "<refresh_token>" }`

#### POST `/logout/`
Blacklist the refresh token. **Requires auth.**

**Body:** `{ "refresh": "<refresh_token>" }`

#### POST `/forgot-password/`
Send password reset email.

**Body:** `{ "email": "user@example.com" }`

#### POST `/reset-password/`
Confirm password reset using token from email.

**Body:** `{ "token": "<reset_token>", "password": "NewPass123!" }`

#### POST `/confirm-email/`
Verify email address using token from confirmation email.

**Body:** `{ "token": "<confirmation_token>" }`

#### GET `/me/`
Return authenticated user profile. **Requires auth.**

#### PATCH `/me/`
Update profile fields. **Requires auth.**

#### POST `/google/`
Authenticate with Google access token.

**Body:** `{ "access_token": "<google_access_token>" }`

#### POST `/resend-confirmation/`
Re-send email confirmation.

**Body:** `{ "email": "user@example.com" }`

---

### Animals — `/api/v1/animals/`

All endpoints require auth. All results scoped to tenant.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/animals/` | List all animals (supports filtering) |
| `POST` | `/animals/` | Create animal |
| `GET` | `/animals/{id}/` | Animal detail |
| `PATCH` | `/animals/{id}/` | Update animal |
| `DELETE` | `/animals/{id}/` | Delete animal |

**Animal fields:**
```json
{
  "id": "uuid",
  "name": "string",
  "code": "string",
  "type": "string",
  "health_status": "healthy|sick|recovering",
  "birth_date": "YYYY-MM-DD",
  "tenant": "uuid"
}
```

---

### Inventory — `/api/v1/inventory/`

#### Supplies

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/supplies/` | List supplies |
| `POST` | `/inventory/supplies/` | Create supply |
| `GET` | `/inventory/supplies/{id}/` | Supply detail |
| `PATCH` | `/inventory/supplies/{id}/` | Update supply |
| `DELETE` | `/inventory/supplies/{id}/` | Delete supply |
| `GET` | `/inventory/supplies/stats/` | Quantities grouped by category |

#### Tools

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/inventory/tools/` | List tools |
| `POST` | `/inventory/tools/` | Create tool |
| `GET` | `/inventory/tools/{id}/` | Tool detail |
| `PATCH` | `/inventory/tools/{id}/` | Update tool |
| `DELETE` | `/inventory/tools/{id}/` | Delete tool |

---

### Production — `/api/v1/production/`

Standard CRUD on production batches.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/production/` | List batches |
| `POST` | `/production/` | Create batch |
| `GET` | `/production/{id}/` | Batch detail |
| `PATCH` | `/production/{id}/` | Update batch |
| `DELETE` | `/production/{id}/` | Delete batch |

---

### Health — `/api/v1/health/`

**Note:** `/api/v1/health/` (no trailing resource) is the DB health check endpoint.
Vaccine endpoints are under `/api/v1/vaccines/` or similar — check Swagger for exact paths.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/vaccines/` | List vaccine records |
| `POST` | `/vaccines/` | Create vaccine record |
| `GET` | `/vaccines/{id}/` | Vaccine detail |
| `PATCH` | `/vaccines/{id}/` | Update vaccine record |
| `DELETE` | `/vaccines/{id}/` | Delete vaccine record |

---

### Notifications — `/api/v1/notifications/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/notifications/recent/` | Yes | Last 10 activity events |

---

### Dashboard — `/api/v1/dashboard/`

Read-only aggregated metrics for the authenticated tenant.

---

### Finance — `/api/v1/finance/`

Read-only financial summary for the authenticated tenant.

---

### Billing — `/api/v1/billing/`

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `POST` | `/billing/activate/` | Yes | Activate a license code |

---

### Utility

| Method | Path | Auth | Description |
|--------|------|:----:|-------------|
| `GET` | `/health/` | No | DB health check — `{"status": "ok"}` |
| `POST` | `/waitlist/` | No | Add email to waitlist (Brevo) |

---

## Error Codes

| HTTP | Meaning |
|------|---------|
| 400 | Validation error — check `detail` for field errors |
| 401 | Missing or expired token |
| 403 | Insufficient role permissions |
| 404 | Resource not found (or not in tenant) |
| 429 | Rate limit exceeded |
| 503 | DB or external service unavailable |
