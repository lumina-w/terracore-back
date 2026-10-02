from billing.wompi_service import PLAN_AMOUNTS_CENTS
from core.admin import _MRR


def test_mrr_estimate_uses_the_price_wompi_charges():
    assert _MRR == {
        "semilla": 2_500_000,
        "profesional": 5_000_000,
        "enterprise": 10_000_000,
    }
    assert {plan: cents // 100 for plan, cents in PLAN_AMOUNTS_CENTS.items()} == _MRR
