import logging
from datetime import datetime, timezone

audit_logger = logging.getLogger("terracore.audit")


def log_action(user, action, model_name, object_id):
    email = getattr(user, "email", str(user))
    timestamp = datetime.now(tz=timezone.utc).isoformat()
    audit_logger.info(
        "[AUDIT] action=%s model=%s id=%s user=%s at=%s",
        action,
        model_name,
        object_id,
        email,
        timestamp,
    )
