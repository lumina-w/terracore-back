from django.db import migrations


class Migration(migrations.Migration):

    # Depende de facilities.0002, no de 0001: al renombrar un FK Django
    # recrea la constraint contra `facilities`, así que esa tabla tiene que
    # existir ya (en produccion la crea el rename de 0002).
    dependencies = [
        ('animals', '0009_animal_sede_fk'),
        ('facilities', '0002_adopt_legacy_sede_tables'),
    ]

    operations = [
        migrations.RenameField(
            model_name='animal',
            old_name='sede',
            new_name='facility',
        ),
    ]
