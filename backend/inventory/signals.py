from django.db.models.signals import post_save
from django.dispatch import receiver

from inventory.models import Tool
from inventory.services import record_tool_maintenance_from_tool


@receiver(post_save, sender=Tool, dispatch_uid="inventory_tool_first_maintenance")
def first_maintenance(sender, instance, created, raw=False, **kwargs):
    """A new tool's last maintenance starts its history, whatever path created it
    (REST, import, `/sync/` or the ORM)."""
    if created and not raw:
        record_tool_maintenance_from_tool(instance)
