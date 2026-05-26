from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0006_add_stock_movement"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockmovement",
            name="reason",
            field=models.CharField(
                blank=True,
                choices=[
                    ("Inventario inicial", "Inventario inicial"),
                    ("Ajuste manual", "Ajuste manual"),
                    ("Vacuna registrada", "Vacuna registrada"),
                    ("Producción registrada", "Producción registrada"),
                ],
                default="",
                max_length=30,
            ),
        ),
    ]
