import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('health', '0003_vaccinerecord_treatment_cost'),
        ('inventory', '0005_supply_nota'),
    ]

    operations = [
        migrations.AddField(
            model_name='vaccinerecord',
            name='supply_used',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='vaccine_records',
                to='inventory.supply',
            ),
        ),
    ]
