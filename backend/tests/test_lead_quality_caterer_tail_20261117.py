"""17 Nov 2026 (Hiten 11:26 PM IST "Yes, fix the caterer name check too"):
lead_quality._TAIL's "X / X CATERING SERVICES" branch had a literal backspace
byte (\\x08) instead of \\b, so it never matched. These pin the fix."""
import pytest
from app.services import lead_quality as lq


def test_source_has_no_backspace_bytes():
    with open(lq.__file__, "rb") as f:
        assert b"\x08" not in f.read()
    assert "\x08" not in lq._TAIL.pattern


@pytest.mark.parametrize("raw,shown", [
    ("Oasis Caterers / Oasis Catering Services", "Oasis Caterers"),
    ("SHARMA CATERERS / SHARMA CATERING SERVICES", "Sharma Caterers"),
    ("Royal Events/ Event Management Solutions", "Royal Events"),
    ("MS Sohna Caterer- Wedding Catering/ Catering services/ Top Veg Catering", "MS Sohna Caterer- Wedding Catering"),
])
def test_slash_services_tail_is_cut(raw, shown):
    assert lq.display_name(raw) == shown
    assert lq.name_needs_cleanup(raw)


@pytest.mark.parametrize("raw", [
    "Oasis Caterers",
    "Sharma Caterers / Tent House",          # slash but no services/solutions word
    "Taj Catering and Events",
    "Uppal Catering Services",                # services but no slash
    "Kumar / Servicestation Caterers",        # 'services' only as part of a longer word
    "Bansal Tent House / Catering Service",   # singular service: not in the pattern (unchanged scope)
])
def test_names_without_the_tail_are_unchanged(raw):
    assert lq.display_name(raw) == raw
    assert not lq.name_needs_cleanup(raw)


def test_existing_tails_still_work():
    assert lq.display_name("WrkPod | Coworking Space in Coimbatore | Shared Office Space") == "WrkPod"
    assert lq.display_name("BINNY CATERER'S & EVENT PLANNER( SINCE 2008)") == "Binny Caterer's & Event Planner"
