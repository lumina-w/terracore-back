from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_tenant_trial_ends_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="nit",
            field=models.CharField(blank=True, default=None, max_length=50, null=True, unique=True),
        ),
    ]
