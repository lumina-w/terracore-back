from django.db import migrations

OPS_CONSOLE_GROUP = "ops_console"


def create_ops_console_group(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.get_or_create(name=OPS_CONSOLE_GROUP)


def delete_ops_console_group(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.filter(name=OPS_CONSOLE_GROUP).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(create_ops_console_group, delete_ops_console_group),
    ]
