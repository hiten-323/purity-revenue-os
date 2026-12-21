"""7 Dec 2026 (Hiten 2:35-2:52 PM IST): daily-30 new-lead tier, WhatsApp no-objection
and email-reply consent reaching Klaviyo, outreach window till 19:30 IST,
unreached retries 3x/day, requested callbacks inside 09:00-21:00 IST."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, WorkflowEvent
from app.services import whatsapp_consent, whatsapp_no_objection as wno, whatsapp_klaviyo, whatsapp_pacer
from app.services.call_intelligence import daily_new_leads as dnl
from conftest import memory_engine

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def db():
    engine = memory_engine()
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _lead(db, **kw):
    kw.setdefault("company", "Rule Test Cafe %s" % kw.get("email", ""))
    kw.setdefault("email", "owner@ruletest.in")
    kw.setdefault("phone", "+919876501234")
    lead = B2BLead(**kw)
    db.add(lead)
    db.commit()
    return lead


def _dest(lead, supplied, transcript="", summary=""):
    return (lead.phone, "the number we called", "")


META = {"call_ref": "call-abc-1", "user_turns": 4}


# ---------------------------------------------------------------- no objection
@pytest.mark.parametrize("outcome", ["INTERESTED", "CALLBACK_REQUESTED", "SEND_INFO_EMAIL", "MEETING_REQUESTED"])
def test_connected_call_without_a_no_records_no_objection(db, outcome, monkeypatch):
    monkeypatch.setattr(whatsapp_pacer, "number_suppressed", lambda n: "")
    lead = _lead(db)
    res = wno.apply(lead, db, outcome, transcript="Agent: catalogue bhejun? Lead: haan bhej do, rate kya hai",
                    summary="interested", call_meta=META, destination_fn=_dest)
    db.commit()
    assert res.get("recorded") is True
    assert lead.consent_status == "NO_OBJECTION" and lead.consent_source == "AI_CALL_NO_OBJECTION"
    assert lead.consent_timestamp is not None
    ev = db.query(WorkflowEvent).filter_by(lead_id=lead.id, event_type="WHATSAPP_CONSENT_RECORDED").one()
    pl = ev.payload if isinstance(ev.payload, dict) else json.loads(ev.payload)
    assert pl["source"] == "AI_CALL_NO_OBJECTION" and "call-abc-1" in pl["evidence"]
    assert pl["consent_status"] == "NO_OBJECTION"


@pytest.mark.parametrize("outcome", ["NO_ANSWER", "BUSY", "VOICEMAIL", "FAILED", "CALLEE_HUNGUP", "WRONG_NUMBER",
                                     "WRONG_PERSON", "OPT_OUT", "NOT_INTERESTED", "REJECTED", "OTHER"])
def test_unreached_or_negative_outcomes_never_get_whatsapp(db, outcome):
    lead = _lead(db)
    res = wno.apply(lead, db, outcome, transcript="x" * 50, call_meta=META, destination_fn=_dest)
    assert not res.get("recorded")
    assert (lead.consent_status or "UNKNOWN") == "UNKNOWN"


@pytest.mark.parametrize("text", ["Lead: WhatsApp pe nahi chahiye, email kar do", "Lead: whatsapp mat bhejo",
                                  "No WhatsApp please", "व्हाट्सएप नहीं", "They did not agree to WhatsApp"])
def test_clear_no_to_whatsapp_blocks(db, text):
    lead = _lead(db)
    res = wno.apply(lead, db, "INTERESTED", transcript=text, call_meta=META, destination_fn=_dest)
    assert not res.get("recorded")


def test_no_call_id_dnc_revoked_declined_and_no_speech_block(db):
    lead = _lead(db)
    assert wno.refusal(lead, db, "INTERESTED", transcript="x" * 40, call_meta={}) == "no call id for this call"
    lead.do_not_call = True
    assert "do_not_call" in wno.refusal(lead, db, "INTERESTED", transcript="x" * 40, call_meta=META)
    lead.do_not_call = False
    lead.consent_status = "REVOKED"
    assert "REVOKED" in wno.refusal(lead, db, "INTERESTED", transcript="x" * 40, call_meta=META)
    lead.consent_status = None
    db.add(WorkflowEvent(lead_id=lead.id, event_type="WHATSAPP_DECLINED", actor="t", channel="phone",
                         payload={}, occurred_at=datetime.utcnow()))
    db.commit()
    assert "decline" in wno.refusal(lead, db, "INTERESTED", transcript="x" * 40, call_meta=META)
    lead2 = _lead(db, email="b@x.in", phone="+919876501235")
    assert "spoke" in wno.refusal(lead2, db, "INTERESTED", transcript="", call_meta={"call_ref": "c2"})


def test_no_objection_never_downgrades_explicit(db):
    lead = _lead(db, consent_status="EXPLICIT", consent_source="AI_CALL_WHATSAPP_REQUEST")
    assert wno.refusal(lead, db, "INTERESTED", transcript="x" * 40, call_meta=META) == "explicit consent already on record"
    with pytest.raises(ValueError):
        whatsapp_consent.record(lead, db, source="AI_CALL_WHATSAPP_REQUEST", evidence="e", status="NO_OBJECTION")


def test_explicit_yes_still_upgrades_no_objection(db):
    lead = _lead(db, consent_status="NO_OBJECTION", consent_source="AI_CALL_NO_OBJECTION", consent_phone="+919876501234",
                 whatsapp_number="+919876501234")
    r = whatsapp_consent.record(lead, db, source="AI_CALL_WHATSAPP_REQUEST", evidence="haan whatsapp pe bhejo")
    assert r["recorded"] and lead.consent_status == "EXPLICIT"


# ---------------------------------------------------------------- gates
def test_consent_gates_accept_the_new_sources(db):
    from app.services.whatsapp_sender import consent_check
    from app.services.gate1_holds import evidence_gaps
    lead = _lead(db, consent_status="NO_OBJECTION", consent_source="AI_CALL_NO_OBJECTION",
                 consent_phone="+919876501234", whatsapp_number="+919876501234")
    assert consent_check(lead)[0] is True
    gaps = evidence_gaps(lead, evidence_hash_present=True, provider_allows=True)
    assert not any(g.startswith("consent_status=") for g in gaps)
    fake = _lead(db, email="c@x.in", phone="+919876501236", consent_status="NO_OBJECTION",
                 consent_source="AI_CALL_WHATSAPP_REQUEST")
    assert any(g.startswith("consent_status=") for g in evidence_gaps(fake, evidence_hash_present=True, provider_allows=True))


def test_call_consent_labels_each_provenance(db):
    now = datetime.utcnow() - timedelta(minutes=5)
    a = _lead(db, consent_status="NO_OBJECTION", consent_source="AI_CALL_NO_OBJECTION", consent_timestamp=now)
    whatsapp_consent  # noqa
    db.add(WorkflowEvent(lead_id=a.id, event_type="WHATSAPP_CONSENT_RECORDED", actor="SYSTEM", channel="whatsapp",
                         payload={"source": "AI_CALL_NO_OBJECTION", "evidence": "x | call_ref: call-77"},
                         occurred_at=now))
    e = _lead(db, email="e@x.in", phone="+919876501237", consent_status="EXPLICIT",
              consent_source="EMAIL_REPLY_WHATSAPP_REQUEST", consent_timestamp=now)
    db.add(WorkflowEvent(lead_id=e.id, event_type="WHATSAPP_CONSENT_RECORDED", actor="SYSTEM", channel="whatsapp",
                         payload={"source": "EMAIL_REPLY_WHATSAPP_REQUEST", "evidence": "yes", "message_id": "<m1@x>"},
                         occurred_at=now))
    db.commit()
    ca, why = whatsapp_klaviyo.call_consent(db, a)
    assert ca is not None and ca.source == "AI_CALL_NO_OBJECTION" and ca.call_id == "call-77", why
    ce, why = whatsapp_klaviyo.call_consent(db, e)
    assert ce is not None and ce.source == "EMAIL_REPLY" and ce.call_id == "<m1@x>", why
    bad = _lead(db, email="f@x.in", phone="+919876501238", consent_status="EXPLICIT", consent_source="website_form",
                consent_timestamp=now)
    assert whatsapp_klaviyo.call_consent(db, bad)[1] == "consent was not recorded on an AI call"
    unk = _lead(db, email="g@x.in", phone="+919876501239", consent_status="UNKNOWN")
    assert whatsapp_klaviyo.call_consent(db, unk)[1] == "consent is not EXPLICIT"


def test_klaviyo_sync_labels_and_paced_event():
    from app.services import klaviyo_sync as ks
    assert ks._src_label({"consent_source": "AI_CALL_NO_OBJECTION"}) == "AI_CALL_NO_OBJECTION"
    assert ks._src_label({"consent_source": "EMAIL_REPLY_WHATSAPP_REQUEST"}) == "EMAIL_REPLY"
    assert ks._src_label({"consent_source": "AI_CALL_WHATSAPP_REQUEST"}) == "AI_CALL"
    assert "no objection" in ks._custom_source({"consent_source": "AI_CALL_NO_OBJECTION", "consent_call_ref": "c1"})


# ---------------------------------------------------------------- email reply consent
def test_email_reply_yes_to_box_email_with_the_ask_in_the_quote(db, monkeypatch):
    lead = _lead(db, phone="+919876501240", whatsapp_number=None, email="h@x.in")
    body = ("Yes, please share. My number 98765 43211\n\nOn Mon, 7 Dec 2026, Hiten wrote:\n"
            "> If WhatsApp is more convenient, I can share our catalogue and B2B pricing there. "
            "If you would like that, simply reply with your WhatsApp number")
    r = whatsapp_consent.capture_email_reply(lead, db, body, message_id="<r1@x>", subject="Re: coffee")
    assert r.get("recorded") is True, r
    assert lead.consent_source == "EMAIL_REPLY_WHATSAPP_REQUEST" and lead.consent_status == "EXPLICIT"


def test_email_reply_without_any_ask_or_whatsapp_word_is_not_consent(db):
    lead = _lead(db, email="i@x.in", phone="+919876501241")
    r = whatsapp_consent.capture_email_reply(lead, db, "Yes interested, send rates", subject="Re: coffee")
    assert not r.get("recorded")


def test_email_reply_stop_whatsapp_revokes(db):
    lead = _lead(db, email="j@x.in", phone="+919876501242")
    r = whatsapp_consent.capture_email_reply(lead, db, "Please don't whatsapp me", subject="Re: coffee")
    assert not r.get("recorded")


# ---------------------------------------------------------------- windows (19:30 IST)
def _ist(h, m, day=7):
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def test_whatsapp_and_autosend_window_ends_1930():
    assert whatsapp_pacer.in_hours(_ist(19, 15)) is True
    assert whatsapp_pacer.in_hours(_ist(19, 31)) is False
    assert whatsapp_pacer.in_hours(_ist(9, 29)) is False
    from app.services import auto_send
    assert auto_send.END.hour == 19 and auto_send.END.minute == 30


def test_ai_call_hours_until_1930(monkeypatch):
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setenv("AI_CALL_BUSINESS_HOURS", "1")
    monkeypatch.delenv("AI_CALL_BUSINESS_HOURS_END", raising=False)
    at = lambda h, m: _ist(h, m).astimezone(timezone.utc).replace(tzinfo=None)
    assert fcp.call_hours_open(at(19, 20))[0] is True
    assert fcp.call_hours_open(at(19, 40))[0] is False
    assert fcp.call_hours_open(at(9, 15))[0] is False


def test_unanswered_retry_three_a_day_and_attempt_ceiling():
    from app.services.call_intelligence import unanswered_retry_followup as u
    from app.services import founder_call_pipeline as fcp
    assert u.max_per_day() == 3
    assert fcp.AI_CALL_MAX_ATTEMPTS_PER_DAY == 3
    assert fcp.TRAI_CALL_START_MIN == 9 * 60 and fcp.TRAI_CALL_END_MIN == 21 * 60


# ---------------------------------------------------------------- daily new-lead tier
def test_daily_new_lead_tier_order_and_cap(db, tmp_path, monkeypatch):
    cfg = tmp_path / "dnl.json"
    a = _lead(db, email="k@x.in", phone="+919876501243", lead_source="daily_batch")
    b = _lead(db, email="l@x.in", phone="+919876501244", lead_source="lead_hunt_x", distance_from_origin=5.0)
    c = _lead(db, email="m@x.in", phone="+919876501245", lead_source="lead_hunt_y", distance_from_origin=50.0)
    called = _lead(db, email="n@x.in", phone="+919876501246", lead_source="lead_hunt_z", ai_call_count=1,
                   last_call_date=datetime.utcnow())
    day = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    cfg.write_text(json.dumps({"days": {day: [{"lead_id": a.id}]}}))
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_FILE", str(cfg))
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    monkeypatch.setattr(dnl, "called_today_ids", lambda db, now=None: set())
    ids = [l.id for l in dnl.select(db, ())]
    assert ids[:3] == [a.id, b.id, c.id] and called.id not in ids
    monkeypatch.setenv("AI_DAILY_NEW_LEAD_CAP", "30")
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 30)
    assert dnl.room(db) == 0 and dnl.select(db, ()) == []
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_ENABLED", "0")
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    assert dnl.select(db, ()) == []
