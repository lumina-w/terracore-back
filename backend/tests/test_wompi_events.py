"""Every Wompi event is stored once and applied only if it is about its charge.

Roadmap 7.1 (IPI): persist Wompi events with a unique key and check amount,
currency and environment before a result moves a charge.
"""

import pytest

from billing.models import Payment, WompiEvent
from tests.test_billing import (
    WOMPI_TEST_SECRET,
    _make_tenant_admin,
    _pending_payment,
    _signed_post,
    _tx_event,
)


def _event(payment, status="APPROVED", **transaction):
    body = _tx_event(payment.wompi_reference, status)
    body["data"]["transaction"].update(
        {"amount_in_cents": payment.amount_in_cents, "currency": "COP", **transaction}
    )
    body["environment"] = "test"
    return body


@pytest.fixture
def payment(settings):
    settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
    tenant, _ = _make_tenant_admin()
    return _pending_payment(tenant)


@pytest.mark.django_db
class TestWompiEvents:
    def test_matching_event_is_stored_and_applied(self, payment):
        assert _signed_post(_event(payment)).status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        stored = WompiEvent.objects.get()
        assert stored.outcome == WompiEvent.Outcome.APPLIED
        assert stored.payment == payment and stored.amount_in_cents == payment.amount_in_cents

    def test_same_event_twice_is_stored_once(self, payment):
        body = _event(payment)
        first = _signed_post(body)
        second = _signed_post(body)
        assert first.status_code == second.status_code == 200
        assert WompiEvent.objects.count() == 1

    @pytest.mark.parametrize(
        "change",
        [{"amount_in_cents": 1}, {"currency": "USD"}],
        ids=["amount", "currency"],
    )
    def test_event_for_another_amount_or_currency_is_not_applied(self, payment, change):
        assert _signed_post(_event(payment, **change)).status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        assert WompiEvent.objects.get().outcome == WompiEvent.Outcome.MISMATCH

    def test_production_event_does_not_move_a_sandbox_charge(self, payment):
        body = _event(payment)
        body["environment"] = "prod"
        _signed_post(body)
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        assert "environment" in WompiEvent.objects.get().detail

    def test_event_for_an_unknown_charge_is_recorded(self, payment):
        body = _event(payment)
        body["data"]["transaction"]["reference"] = "TC-NOT-OURS"
        _signed_post(body)
        assert WompiEvent.objects.get().outcome == WompiEvent.Outcome.UNKNOWN_PAYMENT
