from datetime import timedelta

from django.db import migrations
from django.utils import timezone


def backfill_trial_ends_at(apps, schema_editor):
    Tenant = apps.get_model("core", "Tenant")
    now = timezone.now()
    trial_end = now + timedelta(days=14)

    updated = Tenant.objects.filter(
        billing_status="trial",
        trial_ends_at__isnull=True,
    ).update(trial_ends_at=trial_end)

    print(f"\n  Backfilled trial_ends_at (+14d desde hoy) en {updated} tenant(s).")


def reverse_backfill(apps, schema_editor):
    # Not reversible — clearing trial_ends_at would lock out tenants
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0008_add_referral_code_to_tenant"),
    ]

    operations = [
        migrations.RunPython(backfill_trial_ends_at, reverse_backfill),
    ]
