# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""17 Nov 2026 1:00 PM IST (CRO follow-up): empty company names must not
leave a double space or a dangling preposition in generated email bodies.
Named bodies stay byte-identical. New drafts/emails are blocked until the
lead has a real company name; already-stored drafts (e.g. 6265) still send.
"""
from types import SimpleNamespace
from inspect import getsource

import pytest

from app.services.email_greeting import (
    SAFE_GENERIC,
    came_across_line,
    has_usable_business_name,
    usable_business_name,
)
from app.services.email_sender import NoPitchError, generate_b2b_pitch_email
from app.services.outreach_engine import build_draft, caterer_intro
from app.services import smart_outreach as so
from app.services import warm_followup as wf


class _L(SimpleNamespace):
    def __getattr__(self, name):
        return None


def _lead(**kw):
    base = dict(
        id=1, company="Neemleaf", division="hotel", region="Punjab",
        lead_source="maps", contact_name="Ravi Kumar", city="Pune",
        email="ravi@hotel.com",
    )
    base.update(kw)
    return _L(**base)


SIG = "Warm regards,\nHiten Jain"


_CLAUSES = (
    "while researching food distribution businesses in your region.",
    "while researching retail stores in your region.",
    "while researching modern trade and supermarket outlets in your region.",
    "while researching organizations and workspace facility networks in your region.",
    "while researching hospitality and F&B venues in your region.",
    "while researching businesses in your region.",
    "while researching businesses in your region that may have a potential requirement for our instant coffee range.",
)


def _assert_line_clean(line: str) -> None:
    assert "  " not in line, repr(line)
    assert "came across  " not in line
    assert "came across in " not in line
    assert "We understand  " not in line
    stripped = line.rstrip()
    for prep in ("for", "at", "about", "in", "of"):
        assert not stripped.endswith(" " + prep)
        assert not stripped.endswith(" " + prep + ".")
        assert not stripped.endswith(" " + prep + ",")
        assert f" {prep} ." not in line
        assert f" {prep} ," not in line


# ── helpers ──────────────────────────────────────────────────────────────────

def test_has_usable_business_name():
    assert has_usable_business_name("Neemleaf") is True
    assert has_usable_business_name("FabHotel Yellow Leaf") is True
    assert has_usable_business_name("") is False
    assert has_usable_business_name("   ") is False
    assert has_usable_business_name(None) is False
    assert has_usable_business_name("your company") is False
    assert has_usable_business_name("your business") is False
    assert has_usable_business_name("company") is False
    assert has_usable_business_name("Unknown") is False
    assert has_usable_business_name("-") is False
    assert usable_business_name("") == ""
    assert usable_business_name("Neemleaf") == "Neemleaf"


@pytest.mark.parametrize("company,city,clause", [
    ("Neemleaf Organics", "Patiala", c) for c in _CLAUSES
] + [
    ("Neemleaf Organics", "", c) for c in _CLAUSES
] + [
    ("Neemleaf Organics", None, c) for c in _CLAUSES
])
def test_came_across_named_is_byte_identical_to_historical(company, city, clause):
    city_part = f" in {city}" if city else ""
    historical = f"I came across {company}{city_part} {clause}"
    assert came_across_line(company, city, clause) == historical


@pytest.mark.parametrize("city", ["Patiala", "Ludhiana", "", None])
@pytest.mark.parametrize("clause", _CLAUSES)
def test_came_across_empty_is_clean(city, clause):
    line = came_across_line("", city, clause)
    assert line
    assert line[0] == line[0].upper()
    _assert_line_clean(line)
    assert "{company}" not in line
    if city:
        assert city in line
    else:
        assert "in your region" in line or line.lower().startswith("while researching")


def test_came_across_empty_with_city_uses_city_not_gap():
    line = came_across_line("", "Patiala", "while researching retail stores in your region.")
    assert line == "While researching retail stores in Patiala."
    line = came_across_line(
        "", "Mumbai",
        "while researching businesses in your region that may have a potential requirement for our instant coffee range.",
    )
    assert line == (
        "While researching businesses in Mumbai that may have a potential "
        "requirement for our instant coffee range."
    )
    line = came_across_line("", "", "while researching businesses in your region.")
    assert line == "While researching businesses in your region."


# ── build_draft bodies ───────────────────────────────────────────────────────

def test_build_draft_named_why_line_is_historical():
    d = build_draft(_lead(company="Neemleaf", city="Pune", division="hotel",
                          email="ravi@hotel.com"), None, 0, False, None, SIG)
    expected = "I came across Neemleaf in Pune while researching hospitality and F&B venues in your region."
    assert expected in d["body"]
    # Surrounding characters must not chew into the historical sentence.
    i = d["body"].index(expected)
    assert d["body"][i:i + len(expected)] == expected


def test_build_draft_named_no_city_why_line_is_historical():
    d = build_draft(_lead(company="Neemleaf", city="", division="hotel",
                          email="ravi@hotel.com"), None, 0, False, None, SIG)
    expected = "I came across Neemleaf while researching hospitality and F&B venues in your region."
    assert expected in d["body"]
    assert "came across  " not in d["body"]


def test_build_draft_named_body_has_no_empty_name_gap():
    d = build_draft(_lead(company="FabHotel Yellow Leaf", city="Ludhiana",
                          division="hotel", email="ravi@hotel.com",
                          contact_name="Ravi Kumar"), None, 0, False, None, SIG)
    for line in d["body"].splitlines():
        assert "came across  " not in line
    assert "I came across FabHotel Yellow Leaf in Ludhiana while researching hospitality and F&B venues in your region." in d["body"]


def test_build_draft_empty_company_rephrases_why_and_stays_clean():
    d = build_draft(_lead(company="", city="Mumbai", division="retail",
                          email="support@discountprice.store",
                          contact_name=""), None, 0, False, None, SIG)
    body = d["body"]
    assert SAFE_GENERIC in body or body.startswith("Dear Sir/Madam,")
    assert "While researching retail stores in Mumbai." in body
    assert "I came across  " not in body
    assert "I came across in " not in body
    for line in body.splitlines():
        _assert_line_clean(line)


def test_build_draft_empty_company_no_city_is_clean():
    d = build_draft(_lead(company="", city="", division="retail",
                          email="support@discountprice.store",
                          contact_name=""), None, 0, False, None, SIG)
    assert "While researching retail stores in your region." in d["body"]
    for line in d["body"].splitlines():
        _assert_line_clean(line)


def test_build_draft_followup_empty_drops_for_company():
    # sent_count=1, not intro
    d = build_draft(_lead(company="", city="Mumbai", division="retail",
                          email="a@b.com", contact_name=""), None, 1, False, 7, SIG)
    assert "Following up on my note about coffee supply." in d["body"]
    assert "for ." not in d["body"]
    assert "coffee supply for ." not in d["body"]
    assert "coffee supply for  ." not in d["body"]
    for line in d["body"].splitlines():
        _assert_line_clean(line)


def test_build_draft_followup_named_keeps_historical_line():
    d = build_draft(_lead(company="Neemleaf", city="Pune", division="hotel",
                          email="ravi@hotel.com"), None, 1, False, 7, SIG)
    assert "Following up on my note about coffee supply for Neemleaf." in d["body"]


def test_build_draft_reply_empty_and_named():
    named = build_draft(_lead(company="Neemleaf", email="ravi@hotel.com"),
                        None, 1, True, 2, SIG)
    assert "Thank you for coming back to me about Neemleaf." in named["body"]
    empty = build_draft(_lead(company="", email="a@b.com", contact_name=""),
                        None, 1, True, 2, SIG)
    assert "Thank you for coming back to me." in empty["body"]
    assert "about ." not in empty["body"]
    for line in empty["body"].splitlines():
        _assert_line_clean(line)


# ── caterer ──────────────────────────────────────────────────────────────────

def test_caterer_intro_named_body_is_historical():
    s, b = caterer_intro("Kartik Caterers", "Amit", email="amit@caterer.in")
    assert "We understand Kartik Caterers serves guests at weddings" in b
    assert s == "Coffee for your events: pure coffee at direct factory rates, Kartik Caterers"


def test_caterer_intro_empty_rephrases_and_is_clean():
    s, b = caterer_intro("", "", email="info@caterer.in")
    assert "We understand you serve guests at weddings" in b
    assert "We understand  serves" not in b
    for line in b.splitlines():
        _assert_line_clean(line)


# ── smart_outreach / warm_followup ───────────────────────────────────────────

class _P:
    category = "CAFE"
    category_confidence = 80
    buying_angle = ""
    warmth = "COLD"


def test_smart_outreach_named_body_matches_historical_noticed_line():
    lead = _lead(company="Cafe Mocha", city="Pune", email="ravi@cafe.in",
                 contact_name="Ravi Kumar")
    subj, body = so._render_email_copy(lead, _P(), 1, "intro")
    historical = (
        "I noticed Cafe Mocha in Pune and thought Purity Beans could sit well "
        "on your café menu — consistent premium instant for rush hours without "
        "a full espresso setup."
    )
    assert historical in body


def test_smart_outreach_empty_body_is_clean():
    lead = _lead(company="", city="Pune", email="info@cafe.in", contact_name="")
    subj, body = so._render_email_copy(lead, _P(), 1, "intro")
    assert "I noticed  in " not in body
    assert "your company" not in body
    assert "I noticed a café in Pune and thought Purity Beans could sit well" in body
    for line in body.splitlines():
        _assert_line_clean(line)


def test_warm_followup_named_and_empty(monkeypatch):
    monkeypatch.setattr(wf, "_catalogue", lambda: "https://example.com/cat")
    named = wf.compose(_lead(company="Neemleaf", email="ravi@hotel.com",
                             contact_name="Ravi"), "INTERESTED", stage="followup")
    assert "for Neemleaf" in named["body"]
    empty = wf.compose(_lead(company="", email="support@discountprice.store",
                             contact_name=""), "INTERESTED", stage="followup")
    assert "for your business" not in empty["body"]
    assert "Thank you for taking our call about Purity Beans instant coffee." in empty["body"]
    for line in empty["body"].splitlines():
        _assert_line_clean(line)


# ── new-draft / new-email guard (must not touch send of stored drafts) ───────

def test_generate_b2b_pitch_email_refuses_empty_company():
    with pytest.raises(NoPitchError) as ei:
        generate_b2b_pitch_email(_lead(id=788, company="", email="support@discountprice.store"))
    assert "company name" in str(ei.value)


def test_generate_b2b_pitch_email_refuses_placeholder_company():
    with pytest.raises(NoPitchError):
        generate_b2b_pitch_email(_lead(company="your company", email="a@b.com"))


def test_admission_blocks_sendable_lead_without_a_name(monkeypatch):
    from app.models import models as m
    monkeypatch.setattr("app.services.trust_promoter.may_send", lambda lead: (True, "ok"))
    status, why = m._classify_draft_admission(
        _lead(company="", email="a@b.com", email_trust="VALIDATED")
    )
    assert status == m.BLOCKED_NOT_SENDABLE
    assert "company name" in why


def test_admission_allows_sendable_lead_with_a_name(monkeypatch):
    from app.models import models as m
    monkeypatch.setattr("app.services.trust_promoter.may_send", lambda lead: (True, "ok"))
    status, why = m._classify_draft_admission(
        _lead(company="Neemleaf", email="a@b.com", email_trust="VALIDATED")
    )
    assert status is None
    assert why == "sendable"


def test_admission_empty_name_does_not_override_suppressed(monkeypatch):
    # A bounced lead with no company still follows the existing suppressed path,
    # so this guard does not rewrite already-classified reasons.
    from app.models import models as m
    monkeypatch.setattr("app.services.trust_promoter.may_send",
                        lambda lead: (False, "email_trust=BOUNCED"))
    monkeypatch.setattr("app.services.trust_promoter.normalise",
                        lambda v: (v or "").upper())
    status, why = m._classify_draft_admission(
        _lead(company="", email="support@discountprice.store", email_trust="BOUNCED")
    )
    assert status == m.BLOCKED_SUPPRESSED
    assert "BOUNCED" in why


def test_send_paths_do_not_honour_the_empty_name_guard():
    """The guard must not stop an already-stored draft (e.g. 6265) from sending.

    auto_send.lead_check / send_queue use stored draft bodies and must not
    import or call has_usable_business_name. The empty-name check lives on
    draft *creation* (generate_b2b_pitch_email, admission before_insert,
    sequence_engine, execute_one) only.
    """
    from app.services import auto_send, send_queue
    assert "has_usable_business_name" not in getsource(auto_send)
    assert "has_usable_business_name" not in getsource(send_queue)
