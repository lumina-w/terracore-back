import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("health", "0004_vaccinerecord_supply_used"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveField(
            model_name="vaccinerecord",
            name="responsible",
        ),
        migrations.AddField(
            model_name="vaccinerecord",
            name="responsible",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="vaccine_records",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
