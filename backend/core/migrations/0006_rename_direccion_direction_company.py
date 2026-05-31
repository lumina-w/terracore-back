from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_merge_nit_company'),
    ]

    operations = [
        migrations.RenameField(
            model_name='company',
            old_name='direccion',
            new_name='direction',
        ),
    ]
