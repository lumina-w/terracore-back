from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="notification",
            name="type",
            field=models.CharField(
                choices=[
                    ("animal_created", "Animal creado"),
                    ("animal_updated", "Animal actualizado"),
                    ("animal_deleted", "Animal eliminado"),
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
                    ("stock_low", "Stock bajo"),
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
