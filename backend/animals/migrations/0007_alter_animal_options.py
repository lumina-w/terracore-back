from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('animals', '0006_animal_note'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='animal',
            options={'ordering': ['-created_at']},
        ),
    ]
