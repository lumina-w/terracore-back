from django.db import migrations


def paid_purchases_get_their_payment(apps, schema_editor):
    """A purchase marked paid before payments existed was paid in full on its
    date: record that payment so it stops showing as owed and counts as cash."""
    Purchase = apps.get_model("finance", "Purchase")
    Payment = apps.get_model("finance", "Payment")
    paid = Purchase.objects.filter(status="pagada", deleted_at__isnull=True, total_amount__gt=0)
    Payment.objects.bulk_create(
        Payment(
            tenant_id=p.tenant_id,
            facility_id=p.facility_id,
            direction="pago",
            purchase_id=p.pk,
            date=p.date,
            amount=p.total_amount,
            notes="Pago registrado al marcar la compra como pagada.",
            created_by_id=p.created_by_id,
        )
        for p in paid.exclude(payments__isnull=False)
    )


class Migration(migrations.Migration):
    dependencies = [("finance", "0008_semilla_money_records")]

    operations = [
        migrations.RunPython(paid_purchases_get_their_payment, migrations.RunPython.noop),
    ]
