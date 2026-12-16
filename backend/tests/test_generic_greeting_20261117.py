# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""17 Nov 2026 12:29 PM IST, Hiten (CRO, voice-typed): generic inboxes are greeted
as 'Dear {Business} team,'; named contacts keep their name greeting; nothing is
filtered out; subject/body/caps are otherwise unchanged."""
from types import SimpleNamespace

import pytest

from app.services.email_greeting import (
    SAFE_GENERIC,
    apply_generic_inbox_greeting,
    business_greeting,
    is_generic_inbox,
    outreach_greeting,
    replace_opening_greeting,
)
from app.services.email_sender import _greeting_for, run_bulk_outreach
from app.services.lead_quality import display_name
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
        email="reservation.neemleaf@gmail.com",
    )
    base.update(kw)
    return _L(**base)


# ── is_generic_inbox ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("addr", [
    "info@hotel.com",
    "INFO@HOTEL.COM",
    "reservation@hotel.com",
    "reservations@hotel.com",
    "booking@place.in",
    "bookings@place.in",
    "sales@co.in",
    "contact@co.in",
    "support@co.in",
    "hello@co.in",
    "enquiry@co.in",
    "enquiries@co.in",
    "office@figmentglobal.com",
    "admin@bgtechvista.com",
    "care@foodsone.com",
    "events@itchotels.com",
    "reservation.neemleaf@gmail.com",
    "reservations.jalandhar@clarksinn.in",
    "reservations.vrc@outlook.com",
    "jiomartb2b.care@ril.com",
    "customercare@shop.in",
    "customer-service@shop.in",
    "reachout@santrams.in",
    "accounts@firm.in",
])
def test_generic_inboxes_detected(addr):
    assert is_generic_inbox(addr) is True


@pytest.mark.parametrize("addr", [
    "ravi.kumar@hotel.com",
    "asha@b.in",
    "a@b.in",
    "john.smith@company.com",
    "rahul@gmail.com",
    "classiccaterers108@gmail.com",
    "bansal.trading851@gmail.com",
    "akashmit82@gmail.com",
    "marketingaadityan@hotel.com",
    "",
    None,
    "not-an-email",
    "hoteljoymohali@gmail.com",
])
def test_named_or_personal_inboxes_not_generic(addr):
    assert is_generic_inbox(addr or "") is False


# ── business / outreach greeting ─────────────────────────────────────────────

def test_business_greeting_cleans_name():
    assert business_greeting("BG TECHVISTA") == "Dear BG Techvista team,"
    assert business_greeting("Classic Caterers & Wedding Planners - Best Caterers in Phagwara, Punjab") == (
        "Dear Classic Caterers & Wedding Planners team,"
    )
    assert business_greeting("Claire (I) Enterprises LLP") == "Dear Claire (I) Enterprises team,"


def test_business_greeting_falls_back_when_no_name():
    assert business_greeting("") == SAFE_GENERIC
    assert business_greeting("your company") == SAFE_GENERIC
    assert business_greeting("Unknown") == SAFE_GENERIC
    assert SAFE_GENERIC == "Dear Sir/Madam,"


def test_outreach_greeting_generic_overrides_a_stale_name():
    # Even if the lead has a person's name (or a directory string used as one),
    # a generic inbox is addressed to the business.
    assert outreach_greeting(
        "bookings@fabhotels.com",
        "FabHotel Yellow Leaf",
        "Dear Dr. Babasaheb,",
    ) == "Dear FabHotel Yellow Leaf team,"


def test_outreach_greeting_named_contact_unchanged():
    named = "Dear Asha,"
    assert outreach_greeting("asha@b.in", "Cafe Mocha", named) is named
    assert outreach_greeting("ravi.kumar@hotel.com", "Hotel Park", "Dear Ravi,") == "Dear Ravi,"
    assert outreach_greeting("john@gmail.com", "John Traders", "Dear Sir/Madam,") == "Dear Sir/Madam,"


def test_replace_opening_greeting_keeps_rest_of_body():
    body = "Dear Sir/Madam,\n\nFollowing up on my note about coffee supply.\n\nShall I send the catalogue?"
    out = replace_opening_greeting(body, "Dear Glory Enterprises team,")
    assert out.startswith("Dear Glory Enterprises team,")
    assert out.endswith("\n\nFollowing up on my note about coffee supply.\n\nShall I send the catalogue?")
    # subject-like later lines are not touched
    assert "Following up" in out


def test_replace_opening_greeting_sir_madam_without_dear():
    body = "Sir/Madam,\n\nReply \"rate\" and I will send our trade rate card."
    out = replace_opening_greeting(body, "Dear Radisson Hotel Chandigarh Zirakpur team,")
    assert out == "Dear Radisson Hotel Chandigarh Zirakpur team,\n\nReply \"rate\" and I will send our trade rate card."


def test_replace_opening_greeting_hi_same_line():
    body = "Hi Asha, Hiten here from Pure Pantry Provisions. We’re introducing Purity Beans."
    out = replace_opening_greeting(body, "Dear Neemleaf team,")
    assert out == "Dear Neemleaf team, Hiten here from Pure Pantry Provisions. We’re introducing Purity Beans."


def test_apply_leaves_named_contact_body_untouched():
    body = "Hi Asha,\n\nI’m Hiten from Pure Pantry Provisions."
    assert apply_generic_inbox_greeting("asha@b.in", "Cafe Mocha", body) == body


# ── email_sender._greeting_for ───────────────────────────────────────────────

def test_greeting_for_generic_inbox_uses_business():
    assert _greeting_for(_lead()) == "Dear Neemleaf team,"


def test_greeting_for_named_contact_uses_first_name():
    lead = _lead(email="ravi.kumar@hotel.com", contact_name="Ravi Kumar")
    assert _greeting_for(lead) == "Dear Ravi,"


def test_greeting_for_named_contact_without_name_stays_sir_madam():
    lead = _lead(email="ravi.kumar@hotel.com", contact_name="")
    assert _greeting_for(lead) == "Dear Sir/Madam,"


def test_greeting_for_government_named_contact_unchanged():
    lead = _lead(email="ravi.kumar@gov.in", division="government", contact_name="Ravi Kumar",
                 company="Public Works")
    assert _greeting_for(lead) == "Dear Procurement Team,"


def test_greeting_for_government_generic_inbox_uses_business():
    lead = _lead(email="info@pwd.gov.in", division="government", company="Public Works Department")
    assert _greeting_for(lead) == "Dear Public Works Department team,"


# ── outreach_engine.build_draft / caterer_intro ──────────────────────────────

def test_build_draft_generic_inbox_greets_business():
    d = build_draft(_lead(division="hotel", contact_name="Ravi Kumar"), {}, 0, False, None, "SIG")
    assert d["body"].startswith("Dear Neemleaf team,")
    assert "Dear Ravi" not in d["body"].splitlines()[0]
    # subject path is unchanged (domestic intro subject still applies)
    assert "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee" == d["subject"]


def test_build_draft_named_contact_keeps_decision_maker_or_sir_madam():
    lead = _lead(email="asha@cafe.in", company="Cafe Mocha", contact_name="Asha", division="cafe")
    d = build_draft(lead, {"decision_maker": "Asha"}, 0, False, None, "SIG")
    assert d["body"].startswith("Dear Asha,")


def test_build_draft_named_contact_no_dm_stays_sir_madam():
    lead = _lead(email="asha@cafe.in", company="Cafe Mocha", contact_name="", division="cafe")
    d = build_draft(lead, {}, 0, False, None, "SIG")
    assert d["body"].startswith("Dear Sir/Madam,")


def test_caterer_intro_generic_inbox_uses_dear_business_team():
    s, b = caterer_intro("Kartik Caterers", "Ravi", email="info@kartikcaterers.in")
    assert b.startswith("Dear Kartik Caterers team,")
    assert "Hello Ravi" not in b.splitlines()[0]
    # rest of the approved caterer pitch is untouched
    assert "We understand Kartik Caterers serves guests at weddings" in b
    assert "Direct factory rates: 25% trade + 5% cash discount on Purity Beans jars and jar packs. No middleman, so more of the margin goes to you, our partner." in b and "30%" not in b


def test_caterer_intro_named_email_keeps_hello_name():
    s, b = caterer_intro("Kartik Caterers", "Ravi", email="ravi@kartikcaterers.in")
    assert b.startswith("Hello Ravi,")
    assert s.startswith("Coffee for your events:")


def test_caterer_intro_named_email_no_name_keeps_hello_company_team():
    s, b = caterer_intro("Kartik Caterers", "", email="ravi@kartikcaterers.in")
    assert b.startswith("Hello Kartik Caterers team,")


# ── smart_outreach.render_email ──────────────────────────────────────────────

def test_smart_outreach_generic_inbox_changes_only_greeting():
    p = SimpleNamespace(category="HOTEL")
    generic = _lead(email="info@neemleaf.com", company="Neemleaf", contact_name="Ravi Kumar")
    named = _lead(email="ravi@neemleaf.com", company="Neemleaf", contact_name="Ravi Kumar")
    sg, bg = so.render_email(generic, p, 1, touch="intro")
    sn, bn = so.render_email(named, p, 1, touch="intro")
    s0, b0 = so._render_email_copy(named, p, 1, touch="intro")
    assert sg == sn == "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"
    assert bn == b0 and b0.startswith("Hi Ravi,")
    assert bg.startswith("Dear Neemleaf team,")
    assert bg[len("Dear Neemleaf team,"):] == b0[len("Hi Ravi,"):]


def test_smart_outreach_named_contact_body_matches_raw_copy():
    p = SimpleNamespace(category="DISTRIBUTOR")
    lead = _lead(email="asha@b.in", company="Cafe Mocha", contact_name="Asha", division="distributor")
    s, b = so.render_email(lead, p, 1, touch="intro")
    s0, b0 = so._render_email_copy(lead, p, 1, touch="intro")
    assert b == b0 and b.startswith("Hi Asha,")


# ── warm_followup.compose ────────────────────────────────────────────────────

def test_warm_followup_generic_inbox_greets_business(monkeypatch):
    monkeypatch.setattr(wf, "_catalogue", lambda: "https://example.test/catalogue")
    lead = _lead(email="info@neemleaf.com", company="Neemleaf", contact_name="Ravi Kumar")
    out = wf.compose(lead, "YES", transcript="please send catalogue", stage="followup")
    assert out["body"].startswith("Dear Neemleaf team,")
    assert "Thank you for taking our call" in out["body"]
    assert "Hi Ravi" not in out["body"].splitlines()[0]


def test_warm_followup_named_contact_keeps_hi_name(monkeypatch):
    monkeypatch.setattr(wf, "_catalogue", lambda: "https://example.test/catalogue")
    lead = _lead(email="ravi@neemleaf.com", company="Neemleaf", contact_name="Ravi Kumar")
    out = wf.compose(lead, "YES", transcript="please send catalogue", stage="followup")
    assert out["body"].startswith("Hi Ravi,")


# ── run_bulk_outreach custom body ────────────────────────────────────────────

class _Q:
    def __init__(self, leads):
        self._l = leads
    def filter(self, *a, **k):
        return self
    def all(self):
        return self._l


class _DB:
    def __init__(self, leads):
        self._l = leads
        self.added = []
    def query(self, *a, **k):
        return _Q(self._l)
    def add(self, obj):
        self.added.append(obj)
    def commit(self):
        pass
    def rollback(self):
        pass
    def flush(self):
        pass


def test_run_bulk_outreach_custom_body_generic_vs_named(monkeypatch):
    from app.services import email_sender as es
    seen = []

    def fake_build(to, name, company, subject, body):
        seen.append((to, subject, body))
        return SimpleNamespace(to_email=to, subject=subject, body_text=body)

    monkeypatch.setattr(es, "build_outreach_email", fake_build)
    monkeypatch.setattr(es, "send_email", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no sends")))
    monkeypatch.setenv("ZOHO_APP_PASSWORD", "")
    # recalculate / AgentLog should not explode
    monkeypatch.setattr(es, "CRMTrackerService", SimpleNamespace(
        recalculate_lead_score_and_action=lambda lead: None))

    generic = _lead(email="info@neemleaf.com", company="Neemleaf", contact_name="Ravi",
                    status="QUALIFIED")
    named = _lead(id=2, email="ravi@neemleaf.com", company="Neemleaf", contact_name="Ravi",
                  status="QUALIFIED")
    es.run_bulk_outreach(_DB([generic, named]), simulate=True,
                         custom_body="Hi {contact_name},\nBody for {company}.")
    by = {to: (subj, body) for to, subj, body in seen}
    assert by["info@neemleaf.com"][1].startswith("Dear Neemleaf team,")
    assert by["info@neemleaf.com"][1].endswith("\nBody for Neemleaf.")
    assert by["ravi@neemleaf.com"][1].startswith("Hi Ravi,")
    assert by["ravi@neemleaf.com"][1].endswith("\nBody for Neemleaf.")
    # subjects stay whatever domestic_intro_subject already set; both domestic
    assert by["info@neemleaf.com"][0] == by["ravi@neemleaf.com"][0]
