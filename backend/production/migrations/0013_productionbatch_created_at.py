from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("production", "0012_batch_branch_types_stock_status_origin")]

    operations = [
        migrations.AddField(
            model_name="productionbatch",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=timezone.now),
            preserve_default=False,
        ),
    ]
