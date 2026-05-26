from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("animals", "0003_animal_purchase_price"),
    ]

    operations = [
        # Fill existing nulls before making columns NOT NULL
        migrations.RunSQL(
            sql="UPDATE animals SET birth_date = '2000-01-01' WHERE birth_date IS NULL;",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql="UPDATE animals SET weight_kg = 0.00 WHERE weight_kg IS NULL;",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql="UPDATE animals SET purchase_price = 0.00 WHERE purchase_price IS NULL;",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AlterField(
            model_name="animal",
            name="breed",
            field=models.CharField(max_length=100),
        ),
        migrations.AlterField(
            model_name="animal",
            name="birth_date",
            field=models.DateField(),
        ),
        migrations.AlterField(
            model_name="animal",
            name="weight_kg",
            field=models.DecimalField(decimal_places=2, max_digits=7),
        ),
        migrations.AlterField(
            model_name="animal",
            name="location",
            field=models.CharField(
                choices=[
                    ("porqueriza", "Porqueriza"),
                    ("caballeriza", "Caballeriza"),
                    ("establo_norte", "Establo Norte"),
                    ("establo_sur", "Establo Sur"),
                    ("aprisco", "Aprisco"),
                    ("gallinero", "Gallinero"),
                ],
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="animal",
            name="purchase_price",
            field=models.DecimalField(
                decimal_places=2,
                help_text="Precio de adquisición del animal (COP)",
                max_digits=12,
            ),
        ),
        migrations.AlterField(
            model_name="animal",
            name="type",
            field=models.CharField(
                choices=[
                    ("bovino", "Bovino"),
                    ("porcino", "Porcino"),
                    ("ovino", "Ovino"),
                    ("caprino", "Caprino"),
                    ("equino", "Equino"),
                    ("avicola", "Aves"),
                    ("otro", "Otro"),
                ],
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="animal",
            name="health_status",
            field=models.CharField(
                choices=[
                    ("sano", "Saludable"),
                    ("enfermo", "Enfermo"),
                    ("en_tratamiento", "En tratamiento"),
                    ("cuarentena", "Cuarentena"),
                    ("fallecido", "Fallecido"),
                ],
                default="sano",
                max_length=20,
            ),
        ),
    ]
