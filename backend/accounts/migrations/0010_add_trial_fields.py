from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone


def set_trial_for_existing_users(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    now = timezone.now()
    end = now + timedelta(days=30)
    User.objects.filter(trial_start_date__isnull=True).update(
        trial_start_date=now,
        trial_end_date=end,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_user_avatar"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="trial_start_date",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="user",
            name="trial_end_date",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="user",
            name="trial_status",
            field=models.CharField(
                choices=[("active", "Activo"), ("expired", "Expirado")],
                default="active",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="user",
            name="plan",
            field=models.CharField(
                choices=[
                    ("trial", "Trial"),
                    ("semilla", "Semilla"),
                    ("profesional", "Profesional"),
                    ("enterprise", "Enterprise"),
                ],
                default="trial",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="user",
            name="subscription_status",
            field=models.CharField(
                choices=[
                    ("active", "Activo"),
                    ("inactive", "Inactivo"),
                    ("cancelled", "Cancelado"),
                ],
                default="active",
                max_length=20,
            ),
        ),
        migrations.RunPython(
            set_trial_for_existing_users,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
