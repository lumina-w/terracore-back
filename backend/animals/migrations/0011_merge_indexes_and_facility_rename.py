# Merge de las dos hojas 0010 en animals: los indices tenant+fecha (#35) y el
# rename sede->facility (#37) salieron en paralelo desde 0009.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('animals', '0010_add_tenant_date_indexes'),
        ('animals', '0010_rename_sede_to_facility'),
    ]

    operations = [
    ]
