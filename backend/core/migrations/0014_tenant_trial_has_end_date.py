from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone


def date_open_trials(apps, schema_editor):
    """Give every `trial` tenant without an end date a full trial from today.

    Counting from `created_at` would put long-standing accounts in read-only on
    deploy with no warning; from today they get the banners and the reminders
    before it ends, as migration 0009 did for the previous batch.
    """
    Tenant = apps.get_model("core", "Tenant")
    Tenant.objects.filter(billing_status="trial", trial_ends_at__isnull=True).update(
        trial_ends_at=timezone.now() + timedelta(days=14)
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0013_tenant_name_is_provisional"),
    ]

    operations = [
        migrations.RunPython(date_open_trials, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="tenant",
            constraint=models.CheckConstraint(
                condition=models.Q(("billing_status", "trial"), _negated=True)
                | models.Q(("trial_ends_at__isnull", False)),
                name="tenant_trial_has_end_date",
            ),
        ),
    ]
