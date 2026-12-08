import logging
from contextvars import ContextVar
from datetime import UTC, datetime

audit_logger = logging.getLogger("terracore.audit")

_current_ip: ContextVar[str | None] = ContextVar("audit_ip", default=None)


def client_ip(request) -> str | None:
    """Client address behind one proxy, the same rule as REST_FRAMEWORK["NUM_PROXIES"] = 1."""
    from django.conf import settings

    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    num_proxies = settings.REST_FRAMEWORK.get("NUM_PROXIES") or 0
    if forwarded and num_proxies:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-min(num_proxies, len(parts))]
    return request.META.get("REMOTE_ADDR") or None


class AuditContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_ip.set(client_ip(request))
        try:
            return self.get_response(request)
        finally:
            _current_ip.reset(token)


def _valid_ip(value):
    import ipaddress

    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


def log_action(user, action, model_name="", object_id="", *, tenant=None, detail=None, email=None):
    from core.models import AuditEvent

    is_user = getattr(user, "pk", None) is not None and hasattr(user, "tenant_id")
    user_email = email or (getattr(user, "email", "") if is_user else "")
    if tenant is None and is_user:
        tenant_id = user.tenant_id
    else:
        tenant_id = getattr(tenant, "pk", tenant)
    ip = _valid_ip(_current_ip.get())
    timestamp = datetime.now(tz=UTC).isoformat()
    audit_logger.info(
        "[AUDIT] action=%s model=%s id=%s user=%s ip=%s at=%s",
        action,
        model_name,
        object_id,
        getattr(user, "pk", None) if is_user else None,
        ip,
        timestamp,
    )
    AuditEvent.objects.create(
        tenant_id=tenant_id,
        user=user if is_user else None,
        user_email=user_email or "",
        action=action,
        model_name=model_name or "",
        object_id=str(object_id or ""),
        ip_address=ip,
        detail=detail or {},
    )
