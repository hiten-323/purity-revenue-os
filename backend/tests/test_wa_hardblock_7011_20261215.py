"""8591977190 is never messaged on WhatsApp, in any format. 15 Dec 2026 10:53 PM IST (Hiten): 7011988348 is unblocked (no longer hard-blocked)."""
import pytest
from app.services import whatsapp_pacer as pacer


@pytest.mark.parametrize("num", [
    "8591977190", "+918591977190", "918591977190", "+91 85919 77190", "08591977190",
])
def test_owner_numbers_are_hard_blocked(num):
    assert pacer.number_suppressed(num, block_files=[], strike_files=[]) == "hard-blocked"


def test_only_8591977190_in_the_set_and_7011988348_is_unblocked():
    assert "8591977190" in pacer.HARD_BLOCK and "7011988348" not in pacer.HARD_BLOCK
    for num in ("7011988348", "+917011988348", "917011988348", "+91 70119 88348", "07011988348"):
        assert pacer.number_suppressed(num, block_files=[], strike_files=[]) != "hard-blocked"
    assert pacer.number_suppressed("+919876500001", block_files=[], strike_files=[]) == ""
