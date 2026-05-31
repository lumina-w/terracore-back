from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0015_remove_user_direccion'),
    ]

    operations = [
        migrations.RenameField(
            model_name='user',
            old_name='cargo',
            new_name='position',
        ),
    ]
