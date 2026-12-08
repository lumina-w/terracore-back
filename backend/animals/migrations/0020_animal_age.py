import calendar
from datetime import date

from django.db import migrations, models
from django.utils import timezone


def _add_calendar_months(base: date, months: int) -> date:
    year = base.year + (base.month - 1 + months) // 12
    month = (base.month - 1 + months) % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _format_age(birth_date, today) -> str:
    if not birth_date:
        return ""
    if today <= birth_date:
        return "0 días"
    total_months = (today.year - birth_date.year) * 12 + (today.month - birth_date.month)
    anchor = _add_calendar_months(birth_date, total_months)
    if anchor > today:
        total_months -= 1
        anchor = _add_calendar_months(birth_date, total_months)
    years, months = divmod(total_months, 12)
    weeks, days = divmod((today - anchor).days, 7)
    parts = []
    if years:
        parts.append(f"{years} {'año' if years == 1 else 'años'}")
    if months:
        parts.append(f"{months} {'mes' if months == 1 else 'meses'}")
    if weeks:
        parts.append(f"{weeks} {'semana' if weeks == 1 else 'semanas'}")
    if days:
        parts.append(f"{days} {'día' if days == 1 else 'días'}")
    return ", ".join(parts) if parts else "0 días"


def backfill_animal_age(apps, schema_editor):
    Animal = apps.get_model("animals", "Animal")
    today = timezone.localdate()
    batch = []
    for animal in Animal.objects.only("pk", "birth_date").iterator():
        if animal.birth_date:
            animal.age = _format_age(animal.birth_date, today)
            batch.append(animal)
            if len(batch) >= 500:
                Animal.objects.bulk_update(batch, ["age"])
                batch.clear()
    if batch:
        Animal.objects.bulk_update(batch, ["age"])


class Migration(migrations.Migration):
    dependencies = [
        ("animals", "0019_live_code_unique"),
    ]

    operations = [
        migrations.AddField(
            model_name="animal",
            name="age",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Edad del animal en años, meses, semanas y días",
                max_length=100,
            ),
        ),
        migrations.RunPython(backfill_animal_age, migrations.RunPython.noop),
    ]
