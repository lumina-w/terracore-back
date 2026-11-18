from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0022_user_documento_tipo"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="facility_access_restricted",
            field=models.BooleanField(default=False),
        ),
    ]
