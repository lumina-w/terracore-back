import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0002_add_trial_notification_types"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="titulo",
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AddField(
            model_name="notification",
            name="leida_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="notification",
            name="referencia_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AlterModelOptions(
            name="notification",
            options={"db_table": "notifications", "ordering": ["read", "-created_at"]},
        ),
        migrations.AlterField(
            model_name="notification",
            name="type",
            field=models.CharField(
                choices=[
                    ("animal_created", "Animal creado"),
                    ("animal_updated", "Animal actualizado"),
                    ("animal_deleted", "Animal eliminado"),
                    ("animal_enfermo", "Animal enfermo"),
                    ("supply_created", "Insumo creado"),
                    ("supply_updated", "Insumo actualizado"),
                    ("supply_deleted", "Insumo eliminado"),
                    ("tool_created", "Herramienta creada"),
                    ("tool_updated", "Herramienta actualizada"),
                    ("tool_deleted", "Herramienta eliminada"),
                    ("batch_created", "Lote creado"),
                    ("batch_updated", "Lote actualizado"),
                    ("batch_deleted", "Lote eliminado"),
                    ("vaccine_created", "Vacunación registrada"),
                    ("vaccine_updated", "Vacunación actualizada"),
                    ("vaccine_deleted", "Vacunación eliminada"),
                    ("dosis_completada", "Dosis completada"),
                    ("vacuna_hoy", "Vacuna programada para mañana"),
                    ("vacuna_vencida", "Vacuna vencida sin aplicar"),
                    ("stock_low", "Stock bajo"),
                    ("stock_critico", "Stock crítico"),
                    ("csv_import_request", "Solicitud de importación"),
                    ("csv_import_approved", "Importación aprobada"),
                    ("csv_import_rejected", "Importación rechazada"),
                    ("trial_10_days", "Trial: 10 días restantes"),
                    ("trial_5_days", "Trial: 5 días restantes"),
                    ("trial_expired", "Trial expirado"),
                    ("plan_recommended", "Plan recomendado"),
                    ("welcome", "Bienvenido"),
                ],
                max_length=50,
            ),
        ),
    ]
