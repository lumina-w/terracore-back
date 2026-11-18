from django.db import migrations

# Old species type -> (category, name). The name is only set when the row has none.
LEGACY_TYPES = {
    "platano": ("frutales", "Plátano"),
    "cacao": ("bebidas", "Cacao"),
    "maiz": ("cereales", "Maíz"),
    "cafe": ("bebidas", "Café"),
    "hortalizas": ("hortalizas", "Hortalizas"),
    "otro": ("otro", "Otro"),
}


def forwards(apps, schema_editor):
    Crop = apps.get_model("crops", "Crop")
    rows = Crop._base_manager.all()
    for old, (category, name) in LEGACY_TYPES.items():
        rows.filter(type=old, name="").update(type=category, name=name)
        rows.filter(type=old).update(type=category)


def backwards(apps, schema_editor):
    # Lossy by nature: two old types share "bebidas", so the name tells them apart.
    # A category with no old equivalent goes back to "otro".
    Crop = apps.get_model("crops", "Crop")
    rows = Crop._base_manager.all()
    for old, (category, name) in LEGACY_TYPES.items():
        rows.filter(type=category, name=name).update(type=old)
    rows.filter(type="frutales").update(type="platano")
    rows.filter(type="bebidas").update(type="cacao")
    rows.filter(type="cereales").update(type="maiz")
    legacy = list(LEGACY_TYPES)
    rows.exclude(type__in=legacy).update(type="otro")


class Migration(migrations.Migration):

    dependencies = [
        ("crops", "0004_crop_categories_name_location"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
