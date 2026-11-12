from django.db import migrations


def mark_restricted(apps, schema_editor):
    """Marca como acotado a todo usuario que ya tiene algún acceso por sede.

    Sin esto, un usuario acotado de antes del campo volvería a ver todo el tenant
    en cuanto se le retirara su última sede, que es justo lo que corrige el campo.
    """
    User = apps.get_model("accounts", "User")
    UserFacilityPermission = apps.get_model("facilities", "UserFacilityPermission")
    user_ids = UserFacilityPermission.objects.values_list("user_id", flat=True).distinct()
    User.objects.filter(pk__in=list(user_ids)).update(facility_access_restricted=True)


class Migration(migrations.Migration):

    dependencies = [
        ("facilities", "0004_facility_name_unique_among_live"),
        ("accounts", "0023_user_facility_access_restricted"),
    ]

    operations = [
        migrations.RunPython(mark_restricted, migrations.RunPython.noop),
    ]
