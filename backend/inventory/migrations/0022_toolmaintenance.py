import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill(apps, schema_editor):
    """Each tool's saved maintenance becomes the first row of its history."""
    Tool = apps.get_model("inventory", "Tool")
    ToolMaintenance = apps.get_model("inventory", "ToolMaintenance")
    rows = [
        ToolMaintenance(
            tenant_id=tool.tenant_id,
            tool_id=tool.pk,
            date=tool.last_maintenance,
            cost=tool.maintenance_cost or 0,
            deleted_at=tool.deleted_at,
        )
        for tool in Tool.objects.filter(last_maintenance__isnull=False).iterator()
    ]
    ToolMaintenance.objects.bulk_create(rows, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0021_tool_created_at"),
        ("core", "__first__"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ToolMaintenance",
            fields=[
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("deleted_at", models.DateTimeField(blank=True, null=True)),
                ("version", models.PositiveIntegerField(default=1)),
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("date", models.DateField()),
                (
                    "cost",
                    models.DecimalField(decimal_places=2, help_text="Costo (COP)", max_digits=12),
                ),
                ("notes", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tool_maintenances",
                        to="core.tenant",
                    ),
                ),
                (
                    "tool",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="maintenances",
                        to="inventory.tool",
                    ),
                ),
            ],
            options={
                "db_table": "tool_maintenances",
                "ordering": ["-date", "-created_at"],
                "indexes": [models.Index(fields=["tenant", "date"], name="tool_maint_tenant_date_idx")],
            },
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
