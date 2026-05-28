from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0004_supply_unit_cost_tool_maintenance_cost_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="supply",
            name="nota",
            field=models.TextField(blank=True, default=""),
        ),
    ]
