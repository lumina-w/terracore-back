from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("finance", "0011_purchase_created_at")]

    operations = [
        migrations.AddField(
            model_name="lossrecord",
            name="notes",
            field=models.TextField(blank=True, default=""),
        ),
    ]
