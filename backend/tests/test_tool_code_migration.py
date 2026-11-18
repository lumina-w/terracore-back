"""inventory 0020: live tools sharing a code are renamed before the constraint lands."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("inventory", "0019_supply_created_at")]
AFTER = [("inventory", "0020_tool_tenant_code_live_uniq")]


@pytest.mark.django_db(transaction=True)
def test_duplicate_live_codes_are_renamed_and_the_rest_kept():
    executor = MigrationExecutor(connection)
    executor.migrate(BEFORE)
    apps = executor.loader.project_state(BEFORE).apps
    Tenant = apps.get_model("core", "Tenant")
    Tool = apps.get_model("inventory", "Tool")
    tenant = Tenant.objects.create(name="Dupes", plan="profesional", billing_status="active")
    other = Tenant.objects.create(name="Other", plan="profesional", billing_status="active")
    first = Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
    second = Tool.objects.create(tenant=tenant, name="Pica", code="HER-001")
    third = Tool.objects.create(tenant=tenant, name="Rastrillo", code="HER-001")
    taken = Tool.objects.create(tenant=tenant, name="Hoz", code="HER-001-2")
    foreign = Tool.objects.create(tenant=other, name="Pala", code="HER-001")
    blank = [Tool.objects.create(tenant=tenant, name=f"Sin {i}", code="") for i in range(2)]

    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(AFTER)

    Tool = executor.loader.project_state(AFTER).apps.get_model("inventory", "Tool")
    codes = {t.pk: (t.code, t.version) for t in Tool.objects.all()}
    assert codes[first.pk] == ("HER-001", 1)
    assert codes[taken.pk] == ("HER-001-2", 1)
    assert codes[foreign.pk] == ("HER-001", 1)
    assert {codes[second.pk], codes[third.pk]} == {("HER-001-3", 2), ("HER-001-4", 2)}
    assert all(codes[b.pk] == ("", 1) for b in blank)
