from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0003_add_company'),
    ]

    operations = [
        migrations.AlterField(
            model_name='company',
            name='nit',
            field=models.CharField(blank=True, default='', max_length=30),
        ),
    ]
