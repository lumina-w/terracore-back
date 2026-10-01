from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0020_remove_user_plan"),
    ]

    operations = [
        migrations.AddField(
            model_name="passwordresettoken",
            name="expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
