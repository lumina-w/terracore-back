# El nombre del archivo conserva el término original ("sede") porque ya está
# registrado como aplicado en produccion; renombrarlo haria que Django lo
# volviera a ejecutar. El campo se renombra a `facility` en 0010.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('animals', '0008_add_sync_fields'),
        ('facilities', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='animal',
            name='sede',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='animals', to='facilities.facility'),
        ),
    ]
