"""Topes por plan de usuarios y sedes, en un solo lugar.

`Tenant.plan` es la única fuente del plan. Este módulo lo traduce a los topes
que aplican `UserListCreateView` y `FacilityViewSet`, y a lo que
`GET /billing/status/` publica en `limits`, para que el cliente pinte el modal
"mejora a <plan>" sin duplicar la tabla.

Enterprise no tiene tope (`None`). `next_plan` es el plan al que hay que subir
para ampliar el tope, o `None` si ya no hay más arriba.
"""

PLAN_LIMIT_CODE = "plan_limit_reached"

RESOURCE_USERS = "users"
RESOURCE_FACILITIES = "facilities"

USER_LIMITS = {"semilla": 5, "profesional": 10}
FACILITY_LIMITS = {"semilla": 1, "profesional": 5}

_LIMITS = {RESOURCE_USERS: USER_LIMITS, RESOURCE_FACILITIES: FACILITY_LIMITS}

NEXT_PLAN = {"semilla": "profesional", "profesional": "enterprise"}

PLAN_LABELS = {"semilla": "Semilla", "profesional": "Profesional", "enterprise": "Enterprise"}

_NOUNS = {
    RESOURCE_USERS: ("usuario", "usuarios", "miembros a tu equipo"),
    RESOURCE_FACILITIES: ("sede", "sedes", "sedes"),
}

UPGRADE_URL = "https://terracoreapp.co/#precios"

# Planes que incluyen el módulo Herramientas (`IsProfessionalOrEnterprise`).
TOOLS_PLANS = ("profesional", "enterprise")


def plan_limit(plan, resource):
    return _LIMITS[resource].get(plan)


def count_users(tenant):
    from accounts.models import User

    return User.objects.filter(tenant=tenant).count()


def count_facilities(tenant):
    from facilities.models import Facility

    return Facility.objects.for_tenant(tenant).filter(deleted_at__isnull=True).count()


def _count(tenant, resource):
    return count_users(tenant) if resource == RESOURCE_USERS else count_facilities(tenant)


def limit_snapshot(tenant, resource, used=None):
    plan = tenant.plan
    limit = plan_limit(plan, resource)
    used = _count(tenant, resource) if used is None else used
    return {
        "limit": limit,
        "used": used,
        "remaining": None if limit is None else max(0, limit - used),
        "reached": limit is not None and used >= limit,
        "next_plan": NEXT_PLAN.get(plan),
    }


def plan_limits(tenant):
    """Bloque `limits` de `/billing/status/`."""
    return {
        RESOURCE_USERS: limit_snapshot(tenant, RESOURCE_USERS),
        RESOURCE_FACILITIES: limit_snapshot(tenant, RESOURCE_FACILITIES),
    }


def tools_enabled(plan):
    return plan in TOOLS_PLANS


def limit_reached_body(tenant, resource):
    """Cuerpo del 400 cuando el tenant ya está en su tope, o `None` si puede añadir.

    `code` y `resource` son la clave estable para que el cliente abra el modal de
    mejora sin leer el texto; `detail` sigue siendo el mensaje en español.
    """
    snap = limit_snapshot(tenant, resource)
    if not snap["reached"]:
        return None
    plan = tenant.plan
    singular, plural, upgrade_noun = _NOUNS[resource]
    limit = snap["limit"]
    next_plan = snap["next_plan"]
    noun = singular if limit == 1 else plural
    next_label = PLAN_LABELS.get(next_plan, "un plan superior")
    return {
        "detail": (
            f"Alcanzaste el límite de {limit} {noun} en tu plan {plan.upper()}. "
            f"Mejora a {next_label} para agregar más {upgrade_noun}."
        ),
        "code": PLAN_LIMIT_CODE,
        "resource": resource,
        "current_count": snap["used"],
        "limit": limit,
        "plan": plan.upper(),
        "next_plan": next_plan,
        "upgrade_url": UPGRADE_URL,
    }
