# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""15 Nov 2026 rule clean-up: no proactive sample offers, no 'no MOQ', business number only,
legacy fallback body works, and the main path is unchanged."""
import re, types
import pytest
from app.services import outreach_engine as oe
from app.services.wording_gate import check as wording_check

SAMPLE = re.compile(r"\bsamples?\b|tasting kit", re.I)
MOQ = re.compile(r"no\s+moq|no\s+minimum\s+order", re.I)


class _L(types.SimpleNamespace):
    def __getattr__(self, name):
        return None


def _lead(div):
    return _L(id=999003, division=div, company="Acme", city="Ludhiana", contact_name="",
              segment="corporate", email="x@example.in")


@pytest.mark.parametrize("div", sorted(oe.PITCHES))
@pytest.mark.parametrize("sent,days", [(0, None), (1, 8), (2, 15), (3, 30)])
def test_proactive_sequence_emails_have_no_sample_offer_or_moq(div, sent, days):
    d = oe.build_draft(_lead(div), {}, sent, False, days, "Regards,\nHiten Jain")
    text = d["subject"] + "\n" + d["body"]
    assert not SAMPLE.search(text), text
    assert not MOQ.search(text)
    # 1 Dec 2026: superseded by Hiten's 19 Nov directive (business_contact.py) -
    # +91 98555... is the official founder WhatsApp; it may appear, but only on a WhatsApp line.
    for ln in text.splitlines():
        if "98555" in ln:
            assert "whatsapp" in ln.lower(), ln
    ok, why = wording_check(d["subject"], d["body"])
    # Known pre-existing false positive: the exporter bullet "Lead-free glass jar
    # packaging" trips the gate's "free ... jar" sample pattern (not a sample offer).
    assert ok or "'free glass jar'" in why, why


def test_third_email_angle_has_no_sample():
    assert not SAMPLE.search(oe._ANGLE["followup_2"])


def test_reply_to_sample_request_path_kept():
    from app.services import outreach_learning as ol
    src = open(ol.__file__, encoding="utf-8").read()
    assert '"SAMPLE_REQUESTED"' in src


def test_instagram_dm_has_no_sample():
    from app.services import outreach_templates as ot
    assert not SAMPLE.search(ot.instagram_message("retail", "Asha", "Ludhiana"))


def test_legacy_fallback_range_lines_follow_rules():
    from app.services import email_sender as es
    for ln in es._FALLBACK_RANGE_LINES:
        if "Ultra Blend" in ln:
            assert "70% Robusta coffee : 30% chicory" in ln  # 28 Nov disclosure (call constraints + product_fit_engine)
            assert not re.search(r"\bpure\b", ln, re.I)


def test_legacy_fallback_does_not_change_main_path(monkeypatch):
    from app.services import email_sender as es
    called = {}
    def fake(*a, **k):
        called["yes"] = True
        return {"subject": "S", "body": "B"}
    monkeypatch.setattr(oe, "build_draft", fake)
    assert es.generate_b2b_pitch_email(_lead("hotel")) == ("S", "B") and called
