# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""16 Nov 2026 9:16 PM IST, Hiten (via CRO): "Yes, use the new subject line without the business
name". Domestic intros only; export untouched; bodies unchanged; in-thread replies keep the thread."""
from types import SimpleNamespace

from app.services import outreach_engine as oe

NEW = "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"
PRICING = "Direct factory pricing on Purity Beans instant coffee"  # distributor/trader template (28 Nov)


def _lead(division, company="Hotel Test Grand", **kw):
    base = dict(id=1, company=company, division=division, segment=None, region="Punjab",
                lead_source="maps", searched_category=None, acquisition_source=None,
                lead_owner=None, contact_name="", city="Ludhiana", email="a@b.in")
    base.update(kw)
    return _L(**base)


class _L(SimpleNamespace):
    def __getattr__(self, name):  # any other lead field: blank
        return None


def test_constant_is_exact():
    assert oe.DOMESTIC_INTRO_SUBJECT == NEW
    assert "Hotel" not in NEW and "100%" not in NEW and "up to" not in NEW.lower()


def test_hotel_and_trader_intros_get_new_subject():
    for div, co in (("hotel", "Hotel Test Grand"), ("distributor", "Modern Traders"),
                    ("wholesaler", "Ganpati Enterprises"), ("restaurant", "Swad"), ("cafe", "Brew"),
                    ("supermarket", "Big Mart"), ("caterer", "SS Caterers")):
        d = oe.build_draft(_lead(div, co), {}, 0, False, None, "Hiten")
        assert d["stage"] == "intro"
        assert d["subject"] == (PRICING if div in ("distributor", "wholesaler") else NEW), (div, d["subject"])
        assert co not in d["subject"]


def test_body_unchanged_by_subject_switch(monkeypatch):
    lead = _lead("hotel")
    d_new = oe.build_draft(lead, {}, 0, False, None, "Hiten")
    monkeypatch.setattr(oe, "domestic_intro_subject", lambda l, cur: cur)
    d_old = oe.build_draft(lead, {}, 0, False, None, "Hiten")
    assert d_new["body"] == d_old["body"] and d_old["subject"] != NEW


def test_export_leads_never_get_domestic_subject():
    for kw in ({"division": "exporter"}, {"segment": "export"}, {"lead_source": "export_bot"},
               {"region": "Export - UAE"}, {"country": "UAE"}):
        lead = _lead(kw.pop("division", "distributor"), **kw)
        assert oe.is_export_lead(lead)
        d = oe.build_draft(lead, {}, 0, False, None, "Hiten")
        assert d["subject"] != NEW
    assert not oe.is_export_lead(_lead("hotel"))
    assert not oe.is_export_lead(_lead("hotel", country="India"))


def test_followups_keep_their_subjects():
    # Rule changed 16 Nov 2026 (Hiten, 10:08 PM + 10:24 PM IST): domestic follow-ups use the new subject
    # too; export follow-ups keep their own subject.
    lead = _lead("distributor", "Modern Traders")
    assert oe.build_draft(lead, {}, 1, False, 5, "H")["subject"] == NEW
    assert oe.build_draft(lead, {}, 1, False, 10, "H")["subject"] == NEW
    exp = _lead("exporter", "Global Exim")
    assert oe.build_draft(exp, {}, 1, False, 5, "H")["subject"] == "Following up — Purity Beans for Global Exim"


def test_reply_stays_in_thread():
    lead = _lead("hotel", "Hotel Oscar")
    old = "Hotel Oscar: fallback coffee brand, up to 30% margin"
    assert oe.build_draft(lead, {}, 1, True, 2, "H", last_subject=old)["subject"] == "Re: " + old
    assert oe.build_draft(lead, {}, 1, True, 2, "H", last_subject="Re: RE: " + NEW)["subject"] == "Re: " + NEW
    # no known thread subject -> unchanged legacy reply subject
    assert oe.build_draft(lead, {}, 1, True, 2, "H")["subject"] == "Re: Purity Beans instant coffee — Hotel Oscar"


def test_new_subject_passes_send_gates():
    from app.services.auto_send import content_check
    from app.services import wording_gate
    assert wording_gate.check(NEW, "Hello")[0]
    assert content_check(NEW, "Hello")[0] == "OK"


def test_preview_subject_domestic_and_export():
    from app.services.email_verifier import generate_email_preview
    lead = _lead("distributor", "Modern Traders", contact_name="Raj")
    assert generate_email_preview(lead)["subject"] == PRICING  # distributor lead
    lead = _lead("exporter", "Global Exim", contact_name="Raj")
    assert generate_email_preview(lead)["subject"] != NEW
