"""Gatekeeper alternate-contact capture (3 Dec 2026). Offline: in-memory DB, no dials, no sends."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, WorkflowEvent
from app.services import gatekeeper_altnum as G
from app.services import cold_retry_policy as P
from conftest import memory_engine


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    P.ensure_tables(s)
    s.commit()
    yield s
    s.close()
    eng.dispose()


def mk(db, phone="+919812345678", **kw):
    lead = B2BLead(company=f"Hotel Test {phone}", phone=phone, **kw)
    db.add(lead)
    db.commit()
    return lead


def body(**kw):
    d = dict(outcome="WRONG_PERSON", summary="", transcript="", alt_contact_number="", alt_contact_name="",
             callback_window="", call_ref="ref1", turns=None)
    d.update(kw)
    return SimpleNamespace(**d)


def rows(db, lead):
    return db.execute(text("select phone,label,source,status,note from lead_phone_numbers where lead_id=:l order by id"),
                      {"l": lead.id}).fetchall()


# ---------------------------------------------------------------- extraction
@pytest.mark.parametrize("raw", ["9876501234", "+91 98765 01234", "+91-9876501234", "098765 01234",
                                 "98765-01234", "9 8 7 6 5 0 1 2 3 4", "९८७६५०१२३४", "੯੮੭੬੫੦੧੨੩੪"])
def test_extract_formats(raw):
    assert G.extract_numbers(f"mera number {raw} hai") == ["9876501234"]


def test_extract_skips_own_and_forbidden_and_short():
    t = "9812348495 aur 9876543323 aur 8591977190 aur 12345 aur 9811122233"
    assert G.extract_numbers(t) == ["9811122233"]


def test_extract_landline_needs_std_zero():
    assert G.extract_numbers("office 0164-2212345") == ["1642212345"]
    assert G.extract_numbers("code 1642212345") == []


def test_find_requires_cue_in_transcript():
    t = "user: haan 9876501234 hai\nassistant: ok"
    assert G.find_alt_number(transcript=t)[0] == ""            # no GM/owner referral cue
    t2 = "assistant: kaun decide karta hai?\nuser: GM sir se baat kijiye, unka number 98765 01234\nassistant: shukriya"
    assert G.find_alt_number(transcript=t2)[0] == "9876501234"


def test_find_ignores_numbers_from_assistant_lines():
    t = "assistant: owner ka number 9811122233?\nuser: GM sir busy hain"
    assert G.find_alt_number(transcript=t)[0] == ""


def test_explicit_field_wins_and_own_number_rejected():
    assert G.find_alt_number(explicit="+91 98765 01234", transcript="x")[0] == "9876501234"
    assert G.find_alt_number(explicit="9812348495")[0] == ""
    assert G.find_alt_number(explicit="8591977190")[0] == ""


# ---------------------------------------------------------------- storage
def test_store_explicit_number_sets_row_notes_event_but_no_consent(db):
    lead = mk(db)
    r = G.capture_from_outcome(db, lead, body(alt_contact_number="98765 01234", alt_contact_name="Mr Sharma GM",
                                              callback_window="after 4 PM"))
    db.commit()
    assert r["stored"] is True and r["number"] == "XXXXXX1234"
    rs = rows(db, lead)
    assert len(rs) == 1
    phone, label, source, status, note = rs[0]
    assert phone == "+919876501234" and label == "GM / Alternate contact" and source == "call_gatekeeper_alt"
    assert status == "STANDBY" and "Mr Sharma GM" in note and "after 4 PM" in note
    assert "+919876501234" in lead.qualification_notes and "not WhatsApp consent" in lead.qualification_notes
    ev = db.query(WorkflowEvent).filter_by(lead_id=lead.id, event_type="GATEKEEPER_ALT_CONTACT_SAVED").all()
    assert len(ev) == 1 and "9876501234" not in str(ev[0].payload)
    # consent / DNC / whatsapp untouched
    assert (lead.consent_status or "UNKNOWN") == "UNKNOWN"
    assert not lead.whatsapp_number and not lead.do_not_call
    assert db.query(WorkflowEvent).filter_by(lead_id=lead.id, event_type="WHATSAPP_CONSENT_RECORDED").count() == 0


def test_store_from_transcript(db):
    lead = mk(db)
    t = "assistant: kya GM se baat ho sakti hai?\nuser: GM sir abhi nahi hain, unka direct number likh lo 98111 22233"
    r = G.capture_from_outcome(db, lead, body(transcript=t))
    db.commit()
    assert r["stored"] and rows(db, lead)[0][0] == "+919811122233"


def test_dedup_against_phone_whatsapp_and_existing(db):
    lead = mk(db, whatsapp_number="9811122233")
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="9812345678"))["stored"] is False   # = primary
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="+91 98111 22233"))["stored"] is False  # = wa number
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="9876501234"))["stored"] is True
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="098765-01234"))["stored"] is False   # dup
    db.commit()
    assert len(rows(db, lead)) == 1
    assert lead.qualification_notes.count("9876501234") == 1


def test_never_stores_own_or_forbidden(db):
    lead = mk(db)
    for n in ("9812348495", "9876543323", "8591977190"):
        assert G.capture_from_outcome(db, lead, body(alt_contact_number=n))["stored"] is False
    db.commit()
    assert rows(db, lead) == []


def test_dnc_lead_and_opt_out_not_stored(db):
    dnc = mk(db, phone="+919800000001", do_not_call=True)
    assert G.capture_from_outcome(db, dnc, body(alt_contact_number="9876501234"))["stored"] is False
    ok = mk(db, phone="+919800000002")
    r = G.capture_from_outcome(db, ok, body(outcome="OPT_OUT", alt_contact_number="9876501234"))
    assert r["stored"] is False
    db.commit()
    assert rows(db, dnc) == [] and rows(db, ok) == []
    assert dnc.do_not_call is True                                   # DNC not cleared


def test_blocklisted_number_not_stored(db, monkeypatch):
    from app.services import whatsapp_pacer
    monkeypatch.setattr(whatsapp_pacer, "number_suppressed", lambda n, *a, **k: "on the block list / DND")
    lead = mk(db)
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="9876501234"))["stored"] is False


def test_whatsapp_opt_in_flags_not_set_by_alt_number(db):
    lead = mk(db)
    G.capture_from_outcome(db, lead, body(outcome="WHATSAPP_OPT_IN", alt_contact_number="9876501234"))
    db.commit()
    assert (lead.consent_status or "UNKNOWN") == "UNKNOWN" and not lead.whatsapp_number


def test_kill_switch(db, monkeypatch):
    monkeypatch.setenv("AI_CALL_GATEKEEPER_ALT", "0")
    lead = mk(db)
    assert G.capture_from_outcome(db, lead, body(alt_contact_number="9876501234"))["stored"] is False
    assert rows(db, lead) == []


# ---------------------------------------------------------------- brief / hints / router
def test_brief_and_audit_hints_ask_for_direct_number():
    from app.services.call_intelligence.brief import OBJECTION_PLAYBOOK
    assert "direct or alternate/WhatsApp number" in OBJECTION_PLAYBOOK["NOT_DECISION_MAKER"]
    from app.services.outreach_intelligence import call_audit as A
    for k in ("owner_unavailable_call_later", "owner_unavailable_plain"):
        s = A.HINT_TEMPLATES[k].format(bucket="afternoon (12:30-16:00 IST)", city="Abohar", pct=0)
        assert "number" in s and len(s) <= A.MAX_HINT_CHARS
        ok, why = A.hint_gate(s)
        assert ok, why


def test_router_body_accepts_alt_fields():
    from app.api.founder_router import AICallOutcomeBody
    b = AICallOutcomeBody(lead_id=1, outcome="WRONG_PERSON", alt_contact_number="9876501234", alt_contact_name="GM")
    assert b.alt_contact_number == "9876501234"
    assert AICallOutcomeBody(lead_id=1, outcome="X").alt_contact_number == ""


# ---------------------------------------------------------------- "bheij deo" mining
def test_listening_vocab_has_new_send_variants():
    from app.services.call_intelligence import listening as L
    acc = L._WORKED["ACCEPTED"]
    for p in ("bheij deo", "bhej deo", "bhej dio", "bhej dijiye", "ਭੇਜ ਦਿਓ", "भेज देओ"):
        assert p in acc
    assert "nahi bhejna" in L._FAILED["HARD_NO"] and "ਨਾ ਭੇਜੋ" in L._FAILED["HARD_NO"]
