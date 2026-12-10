from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from billing.models import Payment
from commercial.models import ActivityDaily, CommercialEvent
from core.models import Tenant


def run(**options):
    out = StringIO()
    call_command("seed_commercial_demo", stdout=out, **options)
    return out.getvalue()


@pytest.mark.django_db
def test_seeds_tenants_with_billing_and_activity(settings):
    settings.DEBUG = True
    output = run(tenants=8, days=40)
    assert "8 demo tenants created" in output
    tenants = Tenant.objects.filter(name__startswith="Demo comercial")
    assert tenants.count() == 8
    assert Payment.objects.filter(status=Payment.Status.APPROVED).exists()
    assert ActivityDaily.objects.count() == 40
    assert max(ActivityDaily.objects.values_list("active_users_30d", flat=True)) > 0
    assert CommercialEvent.objects.filter(type="account.created").count() == 8


@pytest.mark.django_db
def test_a_rerun_adds_nothing(settings):
    settings.DEBUG = True
    run(tenants=3, days=20)
    payments = Payment.objects.count()
    assert "0 demo tenants created" in run(tenants=3, days=20)
    assert Payment.objects.count() == payments


@pytest.mark.django_db
def test_refuses_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        run(tenants=1)
