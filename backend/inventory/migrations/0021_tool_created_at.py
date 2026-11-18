from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("inventory", "0020_tool_tenant_code_live_uniq")]

    operations = [
        migrations.AddField(
            model_name="tool",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, default=timezone.now),
            preserve_default=False,
        ),
    ]
