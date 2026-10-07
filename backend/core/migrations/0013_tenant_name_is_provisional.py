from django.db import migrations, models

PROVISIONAL_NAME = "Mi finca"


def flag_google_provisional_tenants(apps, schema_editor):
    """Marca los tenants que nacieron con Google y nunca recibieron un nombre real.

    Sin otra huella en los datos, se reconocen porque el nombre sigue siendo el
    provisional, su Company conserva la misma razon social y su admin tiene
    contrasena inutilizable (el alta con Google no pide una). Un registro manual
    siempre guarda una contrasena. Limitacion: un usuario de Google que ya fijo
    una contrasena sin cambiar el nombre queda sin marcar.
    """
    Tenant = apps.get_model("core", "Tenant")
    Company = apps.get_model("core", "Company")
    User = apps.get_model("accounts", "User")
    candidates = Tenant.objects.filter(name=PROVISIONAL_NAME)
    for tenant in candidates:
        company_ok = Company.objects.filter(tenant=tenant, nombre_legal=PROVISIONAL_NAME).exists()
        admin_unusable = User.objects.filter(
            tenant=tenant, role="admin", password__startswith="!"
        ).exists()
        if company_ok and admin_unusable:
            Tenant.objects.filter(pk=tenant.pk).update(name_is_provisional=True)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0012_tenant_operation_type"),
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="name_is_provisional",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "True mientras `name` es el nombre provisional de una cuenta creada con "
                    "Google, que el usuario no escribió. Se apaga al guardar un nombre real."
                ),
            ),
        ),
        migrations.RunPython(flag_google_provisional_tenants, migrations.RunPython.noop),
    ]
