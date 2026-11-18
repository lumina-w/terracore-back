from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("finance", "0010_merge_statement_paid_purchases")]

    operations = [
        migrations.AddField(
            model_name="purchase",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=timezone.now),
            preserve_default=False,
        ),
    ]
