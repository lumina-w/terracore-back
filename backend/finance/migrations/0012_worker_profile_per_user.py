from django.db import migrations, models


def create_worker_profiles(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Worker = apps.get_model("finance", "Worker")

    # Conserva el perfil más antiguo si datos anteriores crearon más de una
    # ficha para la misma cuenta. Las demás quedan como registros históricos.
    seen_users = set()
    for worker in Worker.objects.exclude(user_id=None).order_by("user_id", "created_at", "id"):
        if worker.user_id in seen_users:
            Worker.objects.filter(pk=worker.pk).update(user_id=None)
        else:
            seen_users.add(worker.user_id)

    for user in User.objects.exclude(tenant_id=None).iterator():
        defaults = {
            "tenant_id": user.tenant_id,
            "name": user.full_name,
            "document": user.documento,
            "phone": user.phone,
            "is_active": user.is_active,
        }
        worker, _ = Worker.objects.get_or_create(user_id=user.pk, defaults=defaults)
        Worker.objects.filter(pk=worker.pk).update(**defaults)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("accounts", "0028_user_created_at"),
        ("finance", "0011_purchase_created_at"),
    ]

    operations = [
        migrations.RunPython(create_worker_profiles, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="worker",
            constraint=models.UniqueConstraint(
                condition=models.Q(("user__isnull", False)),
                fields=("user",),
                name="one_worker_profile_per_user",
            ),
        ),
    ]
