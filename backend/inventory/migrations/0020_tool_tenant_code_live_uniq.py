from django.db import migrations, models
from django.utils import timezone

CODE_MAX = 50


def rename_duplicate_tool_codes(apps, schema_editor):
    """Nothing enforced the code before, so a tenant may already hold two live tools
    with the same one, which would make the constraint fail. The oldest row keeps
    its code; each later one gets a `-2`, `-3`... suffix not used in the tenant,
    with `version` and `updated_at` moved so devices pull the new code."""
    Tool = apps.get_model("inventory", "Tool")
    live = Tool.objects.filter(deleted_at__isnull=True).exclude(code="")
    dupes = (
        live.values("tenant_id", "code")
        .annotate(n=models.Count("id"))
        .filter(n__gt=1)
        .values_list("tenant_id", "code")
    )
    for tenant_id, code in list(dupes):
        taken = set(live.filter(tenant_id=tenant_id).values_list("code", flat=True))
        rows = live.filter(tenant_id=tenant_id, code=code).order_by("updated_at", "id")
        for tool in list(rows)[1:]:
            n = 2
            while True:
                suffix = f"-{n}"
                candidate = f"{code[: CODE_MAX - len(suffix)]}{suffix}"
                if candidate not in taken:
                    break
                n += 1
            taken.add(candidate)
            Tool.objects.filter(pk=tool.pk).update(
                code=candidate,
                version=models.F("version") + 1,
                updated_at=timezone.now(),
            )


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0019_supply_created_at"),
    ]

    operations = [
        migrations.RunPython(rename_duplicate_tool_codes, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="tool",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("deleted_at__isnull", True), models.Q(("code", ""), _negated=True)
                ),
                fields=("tenant", "code"),
                name="tool_tenant_code_live_uniq",
            ),
        ),
    ]
