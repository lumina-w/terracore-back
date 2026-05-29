from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('production', '0004_productionbatch_responsible_fk'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='productionbatch',
            options={'ordering': ['-date']},
        ),
    ]
