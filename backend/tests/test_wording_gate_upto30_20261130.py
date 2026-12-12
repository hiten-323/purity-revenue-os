"""30 Nov 2026 (Hiten 5:46 PM IST "Pause, fix all, then resume."): server wording gate matches box copy_lint.
"up to 30%" is allowed; a bare / flat "30%" stays blocked. Pure function, no I/O, no sends."""
import pytest
from app.services import wording_gate as wg

ALLOWED = [
    "Direct factory rates, up to 30% off. No middleman.",
    "When bought directly from us, you get up to 30% off MRP.",
    "Corporate pricing: upto 30% off.",
    "Up-to 30% margin for you.",
    "UP TO 30 % off on event volumes",
    "Up to 30 per cent off MRP",
    "Save up to 30 on every case",          # "up to 30" without a % sign
    "25% trade discount + 5% cash discount",  # no 30 at all
]
BLOCKED = [
    "Flat 30% off for hotels",
    "30% margin on MRP at direct factory rates",
    "Get 30% off today",
    "30 per cent off MRP",
    "30 percent discount",
    "A 30% margin (25% trade + 5% cash)",
    "up to\n30% off",                        # 'up to' on the previous line does not count
    "Up to 30% off. Or flat 30% for distributors.",  # second bare 30% still blocked
]

@pytest.mark.parametrize("body", ALLOWED)
def test_up_to_30_allowed(body):
    ok, why = wg.check("Purity Beans instant coffee", body)
    assert ok, why

@pytest.mark.parametrize("body", BLOCKED)
def test_flat_30_blocked(body):
    ok, why = wg.check("Purity Beans instant coffee", body)
    assert not ok and "flat 30%" in why

def test_flat_30_in_subject_blocked():
    ok, why = wg.check("30% margin on MRP", "Pure coffee, direct factory rates.")
    assert not ok and "flat 30%" in why

def test_other_rules_unchanged():
    assert not wg.check("s", "We are 100% pure")[0]
    assert not wg.check("s", "Shall I send you a sample?")[0] or not wg.check("s", "free sample jar")[0]
    assert not wg.check("s", "We also sell coffee pods")[0]
    assert not wg.check("s", "up to 30% off, and 4.98 a cup")[0]
    assert wg.check("s", "Direct factory rates, up to 30% off. Pure coffee.")[0]
