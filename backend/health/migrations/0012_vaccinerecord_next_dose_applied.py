from django.db import migrations, models
from django.utils import timezone


def backfill_applied_next_doses(apps, schema_editor):
    """Una próxima dosis cuya fecha ya pasó en un registro con resultado `exitoso`
    se marca como aplicada: sin esto la pantalla se llenaría de "vencidas" que, con
    la regla anterior, nunca contaban. Confirmado por el dueño del producto. Los
    registros con otro resultado o con la fecha por venir no se tocan."""
    VaccineRecord = apps.get_model("health", "VaccineRecord")
    VaccineRecord.objects.filter(result="exitoso", expires_at__lt=timezone.localdate()).update(
        next_dose_applied=True
    )


class Migration(migrations.Migration):
    dependencies = [
        ("health", "0011_quantities_three_decimals"),
    ]

    operations = [
        migrations.AddField(
            model_name="vaccinerecord",
            name="next_dose_applied",
            field=models.BooleanField(
                default=False, help_text="La próxima dosis (expires_at) ya se aplicó"
            ),
        ),
        migrations.AlterField(
            model_name="vaccinerecord",
            name="expires_at",
            field=models.DateField(help_text="Fecha de la próxima dosis"),
        ),
        # Reversible: al deshacer, la columna se elimina con su dato.
        migrations.RunPython(backfill_applied_next_doses, migrations.RunPython.noop),
    ]
