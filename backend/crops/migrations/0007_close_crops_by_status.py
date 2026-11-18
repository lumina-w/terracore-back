from django.db import migrations
from django.db.models import F
from django.utils import timezone

# A crop marked cosechado, perdido or otro before the closure existed becomes a closed
# cycle. Nothing recorded the day it ended, so the closing date is the day of its last
# edit (Bogotá), never before the planting date. Confirmed by the owner.
REASON_BY_STATUS = {
    "cosechado": "cosecha_final",
    "perdido": "perdida_total",
    "otro": "otro",
}
LEGACY_NOTE = "Cerrado con el estado anterior al cierre de ciclo."


def close_by_status(apps, schema_editor):
    Crop = apps.get_model("crops", "Crop")
    now = timezone.now()
    rows = Crop.objects.filter(status__in=REASON_BY_STATUS, close_reason__isnull=True)
    for crop in rows.iterator():
        last_edit = timezone.localdate(crop.updated_at) if crop.updated_at else None
        # A plain update: the date comes from the old `updated_at`, and the new
        # `updated_at` and `version` make every device pull the closed row on its
        # next `/sync/`.
        Crop.objects.filter(pk=crop.pk).update(
            close_reason=REASON_BY_STATUS[crop.status],
            closed_at=max(d for d in (last_edit, crop.planting_date) if d is not None),
            loss_cause="otra" if crop.status == "perdido" else "",
            close_note=LEGACY_NOTE if crop.status == "otro" else "",
            updated_at=now,
            version=F("version") + 1,
        )


def reopen(apps, schema_editor):
    Crop = apps.get_model("crops", "Crop")
    Crop.objects.update(close_reason=None, closed_at=None, loss_cause="", close_note="")


class Migration(migrations.Migration):
    dependencies = [
        ("crops", "0006_crop_cycle_closure"),
    ]

    operations = [
        migrations.RunPython(close_by_status, reopen),
    ]
